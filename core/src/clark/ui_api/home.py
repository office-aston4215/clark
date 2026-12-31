"""Home (board W-10): what the page shows beside the `status` view — the counts, today's
Google Calendar events, the last 30 days of usage, the devices and the database."""

import asyncio
import functools
import hashlib
import logging
from collections import defaultdict, deque
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from time import perf_counter
from typing import NamedTuple
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

import httpx
from postgrest.exceptions import APIError

from clark.common.config import Config
from clark.common.http_pool import PROBE_TIMEOUT_SECONDS
from clark.device.link import hardware_id
from clark.kernel import budget, google, voice_gate
from clark.kernel.db import Db
from clark.kernel.keys import MODEL_PROVIDERS
from clark.kernel.rows import Row
from clark.kernel.status import up
from clark.protocol.contracts import HANDHELD
from clark.ui_api import ops, views

log = logging.getLogger("clark.ui_api.home")

DAYS = 30
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
EVENTS = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
CALENDAR_SECONDS = 60  # one Calendar read serves every app watching Home this long
_calendar: tuple[datetime, dict] | None = None  # the last read: when, and what it gave
DELAY_SECONDS = 2  # the database's delay is measured this often, only while an app shows Home
BEAT_SECONDS = 1  # a new heartbeat shows within this, only while an app shows Home
DELAYS = 30  # and this many are drawn: the last minute
_delays: deque[tuple[float, int | None]] = deque(maxlen=DELAYS)  # (perf_counter, ms), None: no answer


async def owner_zone(db: Db) -> ZoneInfo:
    """The owner's time zone: a "day" on a page is a day there."""
    return ZoneInfo(await db.setting("schedules.default_timezone"))


USAGE = "at,agent_id,task_id,session_id,provider,model,input,output,cache_read,cache_write"


async def usage_rows(db: Db, days: int = DAYS, **eq) -> list[dict]:
    """The usage of the last `days` days and one more (`usage_days` cuts it at the zone's midnight)."""
    since = (datetime.now(UTC) - timedelta(days=days + 1)).isoformat()
    return await db.select("usage", order="id", gt={"at": since}, columns=USAGE, **eq)


_used: WeakKeyDictionary[Db, dict[int, dict]] = WeakKeyDictionary()  # the rows Home read last, by id
LATE = timedelta(minutes=10)  # a row may be stored this long after its `at`: a read goes back that far for it


async def _recent_usage(db: Db) -> list[dict]:
    """`usage_rows`, read whole once and then only what is new: rows are never changed, only deleted with their Agent
    (the caller leaves those out) or long after the page's days."""
    cut = datetime.now(UTC) - timedelta(days=DAYS + 1)
    had = _used.get(db, {})
    since = max((datetime.fromisoformat(r["at"]) for r in had.values()), default=cut + LATE) - LATE
    new = await db.select("usage", order="id", gt={"at": max(since, cut).isoformat()}, columns="id," + USAGE)
    rows = had | {r["id"]: r for r in new}
    _used[db] = {i: r for i, r in rows.items() if datetime.fromisoformat(r["at"]) > cut}
    return list(_used[db].values())


def usage_tokens(r: dict) -> tuple[int, int]:
    """(prompt with cache reads and writes, output)."""
    return (r["input"] or 0) + (r["cache_read"] or 0) + (r["cache_write"] or 0), r["output"] or 0


class _Counts(NamedTuple):
    """One `usage` row as `kernel.budget.cost` reads it; the table keeps no context size."""

    input: int
    output: int
    cache_read: int
    cache_write: int
    context: int | None = None


async def model_prices(db: Db) -> dict[str, dict]:
    """provider -> model id -> its price, as `budgets` last stored models.dev's list. Empty until that first ran."""
    return {r["provider"]: r["models"] for r in await db.select("model_prices")}


def usage_cost(r: dict, prices: dict[str, dict]) -> tuple[float, float] | None:
    """(prompt, output) dollars for one row, split so the card can print both; None when no price is known for the
    model. A provider `prices` does not name (a local model) bills nothing, so it is free rather than unpriced."""
    provider = r["provider"] or "local"
    if provider not in prices:
        return (0.0, 0.0)
    price = prices[provider].get(r.get("model") or "")
    if price is None:
        return None
    counts = _Counts(r["input"] or 0, r["output"] or 0, r["cache_read"] or 0, r["cache_write"] or 0)
    whole = budget.cost(price, counts)
    # The prompt alone, at the tier the whole row was priced at: the output is what the two differ by.
    prompt = budget.cost(price, counts._replace(output=0))
    return (prompt, whole - prompt)


def usage_days(
    rows: list[dict],
    slugs: dict[str, str],
    core: str | None,
    today: date,
    zone: tzinfo,
    days: int = DAYS,
    prices: dict[str, dict] | None = None,
) -> dict:
    """Tokens per day in `zone` for the last `days` days, stacked as Core, the busiest other Agent and the rest; the
    totals by provider. Prompt counts input and cache reads and writes. Each count comes with what it cost in dollars
    (`prices`), so the card can show either; `priced` is false while no price has been read, and a model none is known
    for is named in `unpriced` and left out of the dollars rather than counted free (D-FY)."""
    prices = prices or {}
    first = today - timedelta(days=days - 1)
    per_day: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    day_usd: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    per_agent: dict[str, int] = defaultdict(int)
    providers: dict[str, int] = defaultdict(int)
    provider_usd: dict[str, float] = defaultdict(float)
    unpriced: set[str] = set()
    prompt = output = 0
    prompt_usd = output_usd = 0.0
    for r in rows:
        day = datetime.fromisoformat(r["at"]).astimezone(zone).date()
        if day < first or day > today:
            continue
        p, o = usage_tokens(r)
        agent = slugs.get(r["agent_id"] or "", "-")
        provider = r["provider"] or "local"
        per_day[day][agent] += p + o
        per_agent[agent] += p + o
        providers[provider] += p + o
        prompt, output = prompt + p, output + o
        if (money := usage_cost(r, prices)) is None:
            if model := r.get("model"):
                unpriced.add(model)  # as `key_spent` names them; one with no model at all is only left out
            continue
        day_usd[day][agent] += money[0] + money[1]
        provider_usd[provider] += money[0] + money[1]
        prompt_usd, output_usd = prompt_usd + money[0], output_usd + money[1]
    others = sorted((a for a in per_agent if a not in (core, "-")), key=lambda a: -per_agent[a])
    series = [s for s in (core, others[0] if others else None) if s]
    out_days = []
    for n in range(days):
        d = first + timedelta(days=n)
        by, money = per_day.get(d, {}), day_usd.get(d, {})
        parts = [by.get(s, 0) for s in series]
        usd = [money.get(s, 0.0) for s in series]
        out_days.append(
            {
                "date": d.isoformat(),
                "parts": [*parts, sum(by.values()) - sum(parts)],
                "usd": [*map(_cents, usd), _cents(sum(money.values()) - sum(usd))],
            }
        )
    return {
        "series": [*series, "others"],
        "days": out_days,
        "prompt": prompt,
        "output": output,
        "prompt_usd": _cents(prompt_usd),
        "output_usd": _cents(output_usd),
        "priced": bool(prices),
        "unpriced": sorted(unpriced),
        "providers": [
            {"name": k, "tokens": v, "usd": _cents(provider_usd[k])}
            for k, v in sorted(providers.items(), key=lambda kv: -kv[1])
        ],
    }


def _cents(v: float) -> float:
    """Dollars as the view carries them: enough places for a fraction of a cent, and no float tail in the JSON."""
    return round(v, 6)


def _event(e: dict, account: str) -> dict | None:
    if e.get("status") == "cancelled":
        return None
    start, end = e.get("start") or {}, e.get("end") or {}
    meet = (e.get("conferenceData") or {}).get("conferenceSolution", {}).get("name")
    who = [a.get("displayName") or a.get("email") for a in e.get("attendees") or [] if not a.get("self")]
    return {
        "id": e["id"],
        "account": account,
        "summary": e.get("summary") or "(no title)",
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "all_day": "dateTime" not in start,
        "where": meet or e.get("location") or (who[0] if who else None),
    }


async def schedule(db: Db, now: datetime) -> dict:
    """Today's and tomorrow's events of every connected account, one still running from before included (`timeMin` goes
    by an event's end); an account that did not grant Calendar, one that is signed out and one that fails are named.
    Read again at most each CALENDAR_SECONDS, and when the day changes."""
    global _calendar
    if _calendar and _calendar[0].date() == now.date() and now - _calendar[0] < timedelta(seconds=CALENDAR_SECONDS):
        return _calendar[1]
    day0 = datetime.combine(now.date(), time(), now.tzinfo)
    params = {
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": 250,
        "timeMin": day0.isoformat(),
        "timeMax": (day0 + timedelta(days=2)).isoformat(),
    }
    events, problems, no_permission, signed_out = [], [], [], []
    accounts = await google.accounts(db) or []

    async def one(account: str) -> None:
        try:
            granted = await asyncio.to_thread(google.granted_scopes, account)
            if granted and CALENDAR_SCOPE not in granted:  # none stored: not known yet, so Google is asked
                no_permission.append(account)
                return
            async for page in google.api_for(account).pages(EVENTS, params):
                events.extend(x for e in page.get("items") or [] if (x := _event(e, account)))
        except (google.GoogleError, httpx.HTTPError) as e:  # named on the page; the rest go on
            log.warning("calendar of %s unreadable: %s", account, type(e).__name__)
            (signed_out if google.signed_out(account) else problems).append(account)

    await asyncio.gather(*(one(a) for a in accounts))
    events.sort(key=lambda e: e["start"] or "")
    _calendar = (
        now,
        {
            "events": events,
            "problems": problems,
            "no_permission": no_permission,
            "signed_out": signed_out,
            "accounts": len(accounts),
        },
    )
    return _calendar[1]


def device_line(d: Row, core_host: bool, now: datetime) -> dict:
    """The line under a device's name on Home and its dot: ok, warn (locked) or off."""
    if not voice_gate.connected(d):
        since = d.get("disconnected_at")
        return {
            "line": "Offline" + (f" · {_ago(now - datetime.fromisoformat(since))} ago" if since else ""),
            "dot": "off",
        }
    state = "Locked" if d.get("locked") else "In use" if d.get("screen_on") else "Idle"
    parts = (["Core"] if core_host else []) + [state.lower() if core_host else state]
    if d.get("battery") is not None and d["platform"] in HANDHELD:
        parts.append(f"{d['battery']}%")
    return {"line": " · ".join(parts), "dot": "warn" if d.get("locked") else "ok"}


def _ago(delta: timedelta) -> str:
    s = int(delta.total_seconds())
    return f"{s // 86400}d" if s >= 86400 else f"{s // 3600}h" if s >= 3600 else f"{max(s // 60, 1)}m"


@functools.cache
def this_pc() -> str | None:
    """The device row hash (device-link's) of this computer's Windows app: ui-api runs where Core runs. Read once:
    the hardware does not change."""
    raw = hardware_id()
    return hashlib.sha256(f"windows:{raw}".encode()).hexdigest() if raw else None


async def setup_steps(db: Db, devices: list) -> list[dict] | None:
    """Home's "Set up Clark" list: what a new installation still needs, each step from real rows. None when the owner
    hid it (setting `home.setup_hidden`) or every step is done."""
    if await db.setting("home.setup_hidden"):
        return None
    keys, agents, accounts, said = await asyncio.gather(
        db.select("api_keys", in_={"provider": list(MODEL_PROVIDERS)}, is_null=("broken",), columns="id"),
        db.select("agents", human_channel=True, columns="model"),
        google.accounts(db),
        ops.count(db, "messages", is_null=("from_agent",)),
    )
    # a local model, or a server of the owner's own, needs no account
    own = any(a["model"] and (a["model"]["provider"] == "local" or a["model"].get("base_url")) for a in agents)
    done = {
        "installed": True,  # this process answers
        "model": bool(keys) or own,
        "google": bool(accounts),
        "phone": any(d["platform"] == "android" for d in devices),
        "message": said > 0,
    }
    return None if all(done.values()) else [{"id": k, "done": v} for k, v in done.items()]


async def _view(db: Db, args: dict) -> dict:
    now = datetime.now().astimezone()
    (
        (agents, devices, usage, prices),
        (zone, memories, cal, host),
    ) = await asyncio.gather(  # in two: `gather` types six at most
        asyncio.gather(
            db.select("agents", order="slug", columns="id,slug,enabled,human_channel"),
            db.select("devices", order="created_at"),
            _recent_usage(db),
            model_prices(db),
        ),
        asyncio.gather(owner_zone(db), ops.count(db, "memories"), schedule(db, now), asyncio.to_thread(this_pc)),
    )
    slugs = {a["id"]: a["slug"] for a in agents}
    core = next((a["slug"] for a in agents if a["human_channel"]), None)
    usage = [r for r in usage if r["agent_id"] is None or r["agent_id"] in slugs]  # a removed Agent's rows went with it
    return {
        "now": now.replace(second=0, microsecond=0).isoformat(),  # to the minute: a read within it sends nothing new
        "agents": len(agents),
        "memories": memories,
        "devices": [
            {"id": d["id"], "name": d["name"], "platform": d["platform"]}
            | device_line(d, host is not None and d.get("hardware_hash") == host, now.astimezone(UTC))
            for d in devices
        ],
        "schedule": cal,
        "usage": usage_days(usage, slugs, core, datetime.now(zone).date(), zone, prices=prices),
        "database": {"mode": Config.load().mode},
        "setup": await setup_steps(db, devices),
    }


async def _delay(db: Db, args: dict) -> dict:
    """The time the database API takes to answer one small read, on the way every Clark process uses."""
    now = perf_counter()  # not monotonic: on Windows it moves in steps of 16 ms
    if not _delays or now - _delays[-1][0] >= DELAY_SECONDS / 2:  # a second app reads the first one's
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
                await db.select("system_state", id=1)  # a GET: a POST waits 40 ms more on the way into WSL
            ms = max(1, round((perf_counter() - now) * 1000))
        except (TimeoutError, httpx.HTTPError, APIError):
            ms = None
        _delays.append((now, ms))
    return {"ms": [ms for at, ms in _delays if now - at <= DELAYS * DELAY_SECONDS]}


async def _beats(db: Db, args: dict) -> dict:
    """Each process's last heartbeat. `status` has them too, but its many reads run only every HEARTBEAT_SECONDS, out
    of step with the beats: an age shown from it alone goes up to twice that and never back to 0. `now` is the clock
    of every `at`: the app measures no age on its own."""
    beats, now = await asyncio.gather(db.select("heartbeats", order="id", kind="process"), db.rpc("db_now"))
    clock = datetime.fromisoformat(now)
    return {"now": now, "processes": [{"name": r["id"], "at": r["at"], "up": up(r["at"], clock)} for r in beats]}


views.VIEWS["beats"] = views.ViewSpec((), _beats, every=BEAT_SECONDS)
views.VIEWS["database"] = views.ViewSpec((), _delay, every=DELAY_SECONDS)
views.VIEWS["home"] = views.ViewSpec(
    ("agents", "devices", "settings", "api_keys"), _view, every=60
)  # the calendar and usage: each minute
