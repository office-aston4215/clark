"""When a schedule trigger is due (D-AN). Pure: no database, no clock."""

from datetime import datetime
from itertools import islice
from zoneinfo import ZoneInfo

from cronsim import CronSim


def _after(spec: dict, cursor: dict) -> CronSim:
    zone = ZoneInfo(spec["timezone"])
    # CronSim yields times strictly after its start; for a fixed-time 5-field cron it mimics Debian cron across DST:
    # a time in the spring gap runs once just after the gap, a time in the autumn overlap runs once (fold=0).
    return CronSim(spec["cron"], datetime.fromisoformat(cursor["last_slot"]).astimezone(zone))


def due(spec: dict, cursor: dict, now: datetime) -> tuple[list[datetime], dict]:
    """Slots in (cursor.last_slot, now], aware in spec.timezone, and the new cursor. A cron schedule's first cursor
    is {"last_slot": <its created_at>}, so nothing fires for the past. An `at` fires once when now >= at, even if
    it was already past at creation, then its cursor is {"done": true}."""
    if "at" in spec:
        at = datetime.fromisoformat(spec["at"]).astimezone(ZoneInfo(spec["timezone"]))
        if cursor.get("done") or now < at:
            return [], cursor
        return [at], {"done": True}
    slots = []
    for slot in _after(spec, cursor):
        if slot > now:
            break
        slots.append(slot)
    return slots, ({"last_slot": slots[-1].isoformat()} if slots else cursor)


def next_slot(spec: dict, cursor: dict) -> datetime | None:
    if "at" in spec:
        return None if cursor.get("done") else datetime.fromisoformat(spec["at"])
    return next(_after(spec, cursor), None)


def upcoming(spec: dict, now: datetime, count: int) -> list[datetime]:
    """The next `count` slots after `now`, aware in spec.timezone."""
    if "at" in spec:
        at = datetime.fromisoformat(spec["at"]).astimezone(ZoneInfo(spec["timezone"]))
        return [at] if at > now else []
    return list(islice(_after(spec, {"last_slot": now.isoformat()}), count))


def body(trigger_id: str, slots: list[datetime]) -> str:
    """The event body; its first line is the task title."""
    if len(slots) == 1:
        return f"Schedule {trigger_id}: {slots[0].isoformat()}"
    lines = [f"Schedule {trigger_id}: {len(slots)} runs missed while Clark was not running"]
    return "\n".join(lines + [s.isoformat() for s in slots])
