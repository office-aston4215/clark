"""What each provider key used of its 5 hours, week and month (D-FY). An API key's use is counted by Clark in the key's
unit and measured against the owner's budgets; a subscription's comes from its provider (`read`). Counting is never the
caller's problem: a write that fails is logged."""

import calendar
import logging
from datetime import UTC, datetime, timedelta, tzinfo
from time import monotonic
from typing import Protocol
from zoneinfo import ZoneInfo

from clark.kernel.db import Db

log = logging.getLogger(__name__)
SPANS = ("five_hour", "week", "month")
LONGEST = {"five_hour": timedelta(hours=5), "week": timedelta(days=7), "month": timedelta(days=31)}
UNITS = {"anthropic": "usd", "openai": "usd", "google": "usd", "elevenlabs": "characters", "azure": "hours"}
PRICE_SECONDS = 600  # how long a process uses the prices it read
_prices: dict[str, tuple[float, dict]] = {}  # provider -> (when read, model id -> price)


class TokenCounts(Protocol):
    """One report of tokens, as pricing reads it (providers' `Usage`; the kernel imports no provider)."""

    @property
    def input(self) -> int: ...
    @property
    def output(self) -> int: ...
    @property
    def cache_read(self) -> int: ...
    @property
    def cache_write(self) -> int: ...
    @property
    def context(self) -> int | None: ...


def refresh(span: str, anchor: datetime, n: int, zone: tzinfo) -> datetime:
    """The `n`-th refresh after `anchor` (negative: before it). A month's keeps the anchor's day, or the month's
    last."""
    if span == "five_hour":
        return anchor.astimezone(UTC) + n * LONGEST[span]
    local = anchor.astimezone(zone)
    if span == "week":
        return local + timedelta(days=7 * n)
    years, month = divmod(local.month - 1 + n, 12)
    year = local.year + years
    return local.replace(year=year, month=month + 1, day=min(local.day, calendar.monthrange(year, month + 1)[1]))


def period(span: str, anchor: datetime, now: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    """The period `now` is in: its start and the refresh that ends it."""
    n = (now - anchor) // LONGEST[span]
    while refresh(span, anchor, n, zone) <= now:
        n += 1
    return refresh(span, anchor, n - 1, zone), refresh(span, anchor, n, zone)


def cost(price: dict, usage: TokenCounts) -> float:
    """Dollars for one report of tokens. `price` is models.dev's: per million, with dearer tiers for a long prompt.
    ponytail: a cache written for an hour (Core's) costs more than `cache_write`, which is the five-minute price."""
    prompt = usage.context or usage.input + usage.cache_read + usage.cache_write
    for tier in sorted(price.get("tiers") or [], key=lambda t: t["tier"]["size"]):
        if tier["tier"]["type"] == "context" and prompt > tier["tier"]["size"]:
            price = tier
    each = price["input"]
    return (
        usage.input * each
        + usage.output * price["output"]
        + usage.cache_read * price.get("cache_read", each)
        + usage.cache_write * price.get("cache_write", each)
    ) / 1e6


async def _price(db: Db, provider: str, model: str) -> dict | None:
    held = _prices.get(provider)
    if held is None or monotonic() - held[0] > PRICE_SECONDS:
        rows = await db.select("model_prices", provider=provider)
        if not rows:
            return None  # not fetched yet: asked again at the next call
        held = _prices[provider] = (monotonic(), rows[0]["models"])
    return held[1].get(model)


async def note(db: Db, key_id: str, amount: float | None, model: str | None = None) -> None:
    """The key used `amount` of its unit; None: a model whose price is not known."""
    try:
        await db.insert("key_usage", {"key_id": key_id, "amount": amount, "model": model})
    except Exception as e:  # noqa: BLE001 - only a count
        log.warning("could not count the use of key %s (%s)", key_id, type(e).__name__)


async def spent(db: Db, key_id: str, provider: str, model: str, usage: TokenCounts) -> None:
    """One report of tokens on an API key."""
    try:
        price = await _price(db, provider, model)
        amount = cost(price, usage) if price else None
    except Exception as e:  # noqa: BLE001 - only a count
        log.warning("could not price the use of key %s (%s)", key_id, type(e).__name__)
        amount = None
    await note(db, key_id, amount, model)


async def read(db: Db, key_id: str, windows: dict[str, dict]) -> bool:
    """What the provider said of a subscription: span -> {percent, resets_at}. A span it did not name stays. False when
    it could not be stored."""
    at = datetime.now(UTC).isoformat()
    try:
        await db.upsert("key_windows", [{"key_id": key_id, "span": s, **w, "read_at": at} for s, w in windows.items()])
    except Exception as e:  # noqa: BLE001 - only a reading
        log.warning("could not keep the usage of key %s (%s)", key_id, type(e).__name__)
        return False
    return True


async def view(db: Db, rows: list[dict], now: datetime) -> dict[str, dict]:
    """`api_keys` id -> what the page shows of its use: always the three SPANS, in order."""
    zone = ZoneInfo(await db.setting("schedules.default_timezone"))
    ends: dict[tuple[str, str], datetime] = {}
    amounts: dict[tuple[str, str], float] = {}
    asked = []
    for b in await db.select("key_budgets"):
        since, end = period(b["span"], datetime.fromisoformat(b["refresh_at"]), now, zone)
        ends[b["key_id"], b["span"]], amounts[b["key_id"], b["span"]] = end, b["amount"]
        asked.append({"key_id": b["key_id"], "span": b["span"], "since": since.isoformat()})
    used = {(u["key_id"], u["span"]): u for u in (await db.rpc("key_spent", p=asked) if asked else [])}
    said = {(w["key_id"], w["span"]): w for w in await db.select("key_windows")}

    def counted(id_: str, span: str) -> dict:
        u = used.get((id_, span))
        if u is None:
            return {"span": span, "percent": None, "used": None, "amount": None, "refresh_at": None}
        amount = amounts[id_, span]
        return {
            "span": span,
            "percent": round(u["used"] / amount * 100),
            "used": u["used"],
            "amount": amount,
            "refresh_at": ends[id_, span].isoformat(),
        }

    def told(id_: str, span: str) -> dict:
        w = said.get((id_, span)) or {"percent": None, "resets_at": None}
        # refreshed since: what is used now is not known
        over = w["resets_at"] and datetime.fromisoformat(w["resets_at"]) <= now
        return {
            "span": span,
            "percent": None if over else w["percent"],
            "used": None,
            "amount": None,
            "refresh_at": w["resets_at"],
        }

    out = {}
    for r in rows:
        id_, sub = r["id"], r["kind"] == "token"
        out[id_] = {
            "unit": None if sub else UNITS[r["provider"]],
            "read_at": max((w["read_at"] for (k, _), w in said.items() if k == id_), default=None),
            "unpriced": sorted({m for (k, _), u in used.items() if k == id_ for m in u["unpriced"]}),
            "spans": [(told if sub else counted)(id_, s) for s in SPANS],
        }
    return out
