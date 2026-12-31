"""The voice-report gate, read at call time; nothing polls the calendar."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx

from clark.kernel import google
from clark.kernel.rows import Row
from clark.protocol.liveness import IN_USE_INPUT_SECONDS, INPUT_REPORT_SECONDS

LADDER_SOURCE = "report_ladder"  # the source of the events that ask Core to tell high reports by voice


def connected(device: Row) -> bool:
    """Connected = connected_at set and not disconnected since."""
    return device["connected_at"] is not None and (
        device["disconnected_at"] is None
        or datetime.fromisoformat(device["disconnected_at"]) < datetime.fromisoformat(device["connected_at"])
    )


# A device reports its last input only every INPUT_REPORT_SECONDS, so the stored value can be that much older than the
# real one: the window is widened by it, and a False flip may come that late but never early. (`notice.in_use` on the
# device itself reads the live value, counts unknown as in use and uses `<=`: a different question on purpose.)
IN_USE_WINDOW = timedelta(seconds=IN_USE_INPUT_SECONDS + INPUT_REPORT_SECONDS)


def _instant(value) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def in_use(row: dict, now: datetime) -> bool | None:
    """Screen on, unlocked and the owner's input within `IN_USE_INPUT_SECONDS` (D-J). None while any of the three is
    unknown: an unknown value is no event."""
    last = _instant(row.get("last_input_at"))
    if row.get("screen_on") is None or row.get("locked") is None or last is None:
        return None
    return row["screen_on"] is True and row["locked"] is False and now - last < IN_USE_WINDOW


async def busy_calendars(db) -> list[dict]:
    """The calendars whose events keep Clark from speaking up: `notify.busy_calendars`, else the main one."""
    if chosen := await db.setting("notify.busy_calendars"):
        return chosen
    account = (await db.setting("google.pubsub"))["account"]
    return [{"account": account, "calendar": "primary"}] if account else []


async def busy(db, now: datetime) -> bool | None:
    """An event of `busy_calendars` is in progress at `now` (D-BC: any event, all-day and free ones included).
    `events.list` returns events whose end is after timeMin and whose start is before timeMax."""
    calendars = await busy_calendars(db)
    if not calendars:
        return None  # nothing to read
    for c in calendars:
        page = await google.api_for(c["account"]).call(
            "GET",
            f"https://www.googleapis.com/calendar/v3/calendars/{google.path_segment(c['calendar'])}/events",
            params={
                "timeMin": now.isoformat(timespec="seconds"),
                "timeMax": (now + timedelta(seconds=1)).isoformat(timespec="seconds"),
                "singleEvents": "true",
                "maxResults": 1,
            },
            retry=False,  # the gate answers "calendar unreadable" at once; it must not wait out a 429 or 5xx
        )
        if page.get("items"):
            return True
    return False


async def unread(db, core_id: str) -> list[dict]:
    """Core's unread finished rows to the owner that are reports (a `report`, or a `conversation` span nobody heard)
    or critical rows, oldest first. Two queries: heard conversation spans, every one ever spoken,
    are never read."""
    common = {"order": "created_at", "is_null": ("to_agent", "read_at"), "from_agent": core_id, "streaming": False}
    rows = await db.select("messages", in_={"label": ["report", "critical"]}, **common)
    rows += await db.select("messages", label="conversation", unheard=True, **common)
    return sorted(rows, key=lambda r: r["created_at"])


def whereabouts(device: Row, home: dict | None) -> tuple[bool, str | None]:
    """(at home, the named place). What the phone last said counts only while it may read its location, and "at home"
    only while a home is set: without them no event would ever take it back."""
    if "location" not in (device["capabilities"] or []):
        return False, None
    return bool(device["at_home"] and home), device["place"] or None


def placed(devices: list[dict], home: dict | None) -> list[dict]:
    """`devices` as `_place` may read them: while no home is set, a stored "at home" is an old word, so unknown."""
    return devices if home else [d | {"at_home": None} for d in devices]


def _place(device: dict) -> tuple[bool, str | None] | None:
    """The device's own place, None when it knows none."""
    if "location" not in (device.get("capabilities") or []) or (
        device.get("at_home") is None and device.get("place") is None
    ):
        return None
    return bool(device.get("at_home")), device.get("place") or None


def on_the_owner(devices: list[dict]) -> list[dict]:
    """The devices whose place is the owner's: the worn watches that know theirs, else every device but a watch. A
    phone left at home, or a watch charging there, must not say the owner is there."""
    worn = [d for d in devices if d.get("platform") == "wear" and d.get("worn") and _place(d)]
    return worn or [d for d in devices if d.get("platform") != "wear"]


def with_the_owner(devices: list[dict]) -> list[dict]:
    """Without the devices known to be elsewhere than the worn watch: a report spoken there is heard by others."""
    places = [_place(d) for d in on_the_owner(devices) if d.get("platform") == "wear"]
    return [d for d in devices if not places or _place(d) in (None, *places)]


def quiet_end(hours: dict | None, zone: ZoneInfo, now: datetime) -> datetime | None:
    """When the quiet hours in progress at `now` end; None outside them. They may run over midnight."""
    if not hours:
        return None
    local = now.astimezone(zone)
    start, end = time.fromisoformat(hours["from"]), time.fromisoformat(hours["to"])
    at = local.time()
    if not (start <= at < end if start < end else at >= start or at < end):
        return None
    day = local.date() + timedelta(days=1 if at >= end else 0)
    return datetime.combine(day, end, zone).astimezone(now.tzinfo)


async def quiet_until(db, now: datetime) -> datetime | None:
    """The end of the quiet hours (`notify.quiet_hours`) in progress: until then no report is spoken unasked and none
    rings. Critical reports and Core's own calls do not read it."""
    hours = await db.setting("notify.quiet_hours")
    return quiet_end(hours, ZoneInfo(await db.setting("schedules.default_timezone")), now) if hours else None


async def eligible(db, now: datetime) -> tuple[bool, str]:
    """(eligible, why): the three conditions in words; any one is enough. In quiet hours only the owner's own
    conversation is."""
    quiet = await quiet_until(db, now) is not None
    home = await db.setting("notify.home")
    all_devices = placed(await db.select("devices", order="created_at"), home)
    devices = [d for d in all_devices if connected(d)]
    open_rows = await db.select("conversations", is_null=("closed_at",))  # at most one (unique index)
    spoke = "no"
    if open_rows:
        names = {d["id"]: d["name"] for d in all_devices}
        spoke = f"yes ({names.get(open_rows[0]['device_id'], 'unknown device')})"
    earphones = any(d["earphones"] for d in with_the_owner(devices))  # the ones a report can go to
    where = [whereabouts(d, home) for d in on_the_owner(devices)]
    at_home = any(h for h, _ in where)
    spoken = {p["name"] for p in await db.setting("notify.places") or [] if p.get("speak")}
    place = next((p for _, p in where if p in spoken), None)
    there = at_home or place is not None  # a place the owner opened follows home's rule
    try:
        is_busy = await busy(db, now) if there and not quiet else None
    except (
        google.GoogleError,
        httpx.HTTPError,
        ValueError,
    ) as e:  # HTTPError: no internet; ValueError: a bad calendar id
        free, calendar = False, f"unreadable ({getattr(e, 'reason', None) or str(e) or type(e).__name__})"
    else:
        free = is_busy is not True
        calendar = (
            "not checked"
            if not there or quiet
            else "no calendar configured"
            if is_busy is None
            else "busy"
            if is_busy
            else "free"
        )
    why = (
        f"{'quiet hours; ' if quiet else ''}earphones: {'yes' if earphones else 'no'}; at home: {'yes' if at_home else 'no'}"
        f"{f', at {place}: yes' if place else ''}, calendar {calendar}; owner spoke first: {spoke}"
    )
    return (not quiet and (earphones or (there and bool(free)))) or bool(open_rows), why
