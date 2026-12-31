"""The owner's health data for an Agent with `permissions.health`: what was measured (`health_read`), and the heart rate
now, from a worn watch (`health_measure`). Values go to the model only, never a log."""

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from clark.agent.context import ToolContext
from clark.agent.tools.phone import ask_device, unanswered
from clark.agent.tools.schema import text_schema
from clark.common.text import printable
from clark.kernel import health
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.kernel.voice_gate import connected
from clark.protocol.contracts import HealthMeasure

BY_DAY = timedelta(days=2)  # a longer range of heart rate or blood oxygen is given by day
MOST = 300  # lines in one answer
LONGEST = timedelta(hours=25)  # how long before the range a sample in it can begin: a day's steps, a sleep


def _age(d: timedelta) -> str:
    minutes = max(0, int(d.total_seconds() // 60))
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def _at(t: datetime, zone: ZoneInfo) -> str:
    return t.astimezone(zone).strftime("%Y-%m-%d %H:%M")


def _when(text: str, zone: ZoneInfo, end: bool) -> datetime:
    """An ISO datetime, in the owner's zone when it names none; a bare date is that day's start, or its `end`."""
    try:
        return datetime.combine(date.fromisoformat(text), time.max if end else time.min, zone)
    except ValueError:  # not a bare date
        t = datetime.fromisoformat(text)
        return t if t.tzinfo else t.replace(tzinfo=zone)


def _line(r: dict, zone: ZoneInfo) -> str:
    kind, low, high = r["kind"], r["low"], r["high"]
    start, end = _at(r["start_at"], zone), _at(r["end_at"], zone)
    at = f"{start} to {end}" if kind in ("steps", "sleep") else end
    extra = ""
    if kind == "blood_pressure" and low is not None:
        extra = f"/{low:g}"
    elif low is not None and high is not None:
        extra = f" (lowest {low:g}, highest {high:g})"
    return f"{at}: {r['value']:g}{extra} {health.UNITS[kind]}, from {r['source']}"


def _days(rows: list[dict], zone: ZoneInfo) -> list[str]:
    days = defaultdict(list)
    for r in rows:
        days[r["start_at"].astimezone(zone).date()].append(r)
    out = []
    for day, rs in days.items():
        low, high = (
            pick(r["value"] if r[k] is None else r[k] for r in rs) for pick, k in ((min, "low"), (max, "high"))
        )
        out.append(
            f"{day}: average {sum(r['value'] for r in rs) / len(rs):.0f}, lowest {low:g}, highest {high:g} "
            f"{health.UNITS[rs[0]['kind']]}, from {' and '.join(sorted({r['source'] for r in rs}))}"
        )
    return out


def health_tools(
    agent_row: dict, ctx: ToolContext, open_ask=ask_device, clock=lambda: datetime.now(UTC)
) -> list[ToolSpec]:
    async def health_read(a: dict) -> ToolResult:
        kind, now = a.get("kind"), clock()
        if kind not in health.KINDS:
            return failure(f"kind must be one of {', '.join(health.KINDS)}.", "invalid_arguments", effect_state="none")
        zone = ZoneInfo(await ctx.db.setting("schedules.default_timezone"))
        try:
            until = _when(a["to"], zone, True) if a.get("to") else now
            since = _when(a["from"], zone, False) if a.get("from") else until - timedelta(days=1)
            begin = since - LONGEST
        except (TypeError, ValueError, OverflowError):
            return failure("from and to must be ISO datetimes or dates.", "invalid_arguments", effect_state="none")
        if since > until:
            return failure("from is after to.", "invalid_arguments", effect_state="none")
        rows = [
            r
            for r in await health.load(ctx.db, kind, begin)
            if (r["start_at"] >= since or r["end_at"] > since) and r["start_at"] <= until
        ]
        if not rows:
            return ToolResult(f"No {kind} between {since.isoformat()} and {until.isoformat()}.", effect_state="none")
        by_day = until - since > BY_DAY and kind in ("heart_rate", "blood_oxygen")
        lines = _days(rows, zone) if by_day else [_line(r, zone) for r in rows]
        cut = [f"({len(lines) - MOST} earlier lines left out: ask for a shorter range.)"] if len(lines) > MOST else []
        newest = f"The newest is {_age(now - rows[-1]['end_at'])} old."
        return ToolResult("\n".join([*cut, *lines[-MOST:], newest]), effect_state="none")

    async def health_measure(_: dict) -> ToolResult:
        watches = [d for d in await ctx.db.select("devices", platform="wear") if "health" in (d["capabilities"] or [])]
        if not watches:
            return failure("No watch offers health data.", "health_refused", effect_state="none")
        worn = [d for d in watches if connected(d) and d.get("worn")]
        if not worn:
            return failure(
                "The watch is not connected, or not on the owner's wrist.", "health_refused", effect_state="none"
            )
        answer = await open_ask(worn[0]["id"], HealthMeasure(request=uuid.uuid4()))
        if text := unanswered(answer, False, who="device", name="watch"):
            return text
        if answer.get("bpm") is None or answer.get("at") is None:
            why = printable(answer.get("error") or "no value", newlines=False)
            return failure(f"Not measured: {why}", "health_refused", effect_state="none")
        zone = ZoneInfo(await ctx.db.setting("schedules.default_timezone"))
        at = _at(datetime.fromisoformat(answer["at"]), zone)
        return ToolResult(f"Heart rate {answer['bpm']:g} bpm at {at}.", effect_state="none")

    return [
        ToolSpec(
            "health_read",
            "Read the owner's health data: heart_rate, blood_oxygen, blood_pressure, steps (a day's count so far) or "
            "sleep. Optional from and to (ISO datetimes, or dates for whole days; default the last 24 hours); more than 2 days of heart_rate or "
            "blood_oxygen are given by day. Phone data can be hours late: always say when a value was measured. Report "
            "numbers; do not diagnose. Do not save values to memory unless the owner asks.",
            text_schema({"kind": f"One of {', '.join(health.KINDS)}."}, {"from": "Start.", "to": "End."}),
            health_read,
            effect=False,
        ),
        ToolSpec(
            "health_measure",
            "Measure the owner's heart rate now (up to 30 seconds; the watch must be worn). Blood pressure and blood "
            "oxygen cannot be started: ask the owner to measure, then use health_read. Say when the value was "
            "measured; do not diagnose. Do not save values to memory unless the owner asks.",
            text_schema({}),
            health_measure,
            effect=False,
        ),
    ]
