"""Reading `health_samples`: two sources of the same minutes, and when a value crossed a trigger's threshold."""

from datetime import datetime, timedelta

UNITS = {"heart_rate": "bpm", "blood_oxygen": "%", "blood_pressure": "mmHg", "steps": "steps", "sleep": "min"}
KINDS = tuple(UNITS)  # what an Agent may ask for; `asleep` (1 or 0 from its time on) is only the sleep trigger's
GAP = timedelta(minutes=30)  # a longer pause (the watch was off) ends a run that must last
COLUMNS = "kind,start_at,end_at,value,low,high,source"  # never `external_id`: a device's text


def merged(rows: list[dict]) -> list[dict]:
    """One row per start, oldest first: Health Connect's before the watch's; of a day's steps the larger."""
    out: dict = {}
    for r in rows:
        old = out.get(r["start_at"])
        if old is None or (r["value"] > old["value"] if r["kind"] == "steps" else r["source"] == "health_connect"):
            out[r["start_at"]] = r
    return [out[at] for at in sorted(out)]


async def load(db, kind: str, since: datetime) -> list[dict]:
    """The merged samples that start after `since`, their times as datetimes."""
    rows = await db.select("health_samples", columns=COLUMNS, kind=kind, gt={"start_at": since.isoformat()})
    return merged([{**r, **{k: datetime.fromisoformat(r[k]) for k in ("start_at", "end_at")}} for r in rows])


def _past(spec: dict, value: float) -> bool:
    if "value" in spec:
        return bool(value) == (spec["value"] == "asleep")
    return value > spec["above"] if "above" in spec else value < spec["below"]


def run_start(rows: list[dict], spec: dict) -> datetime | None:
    """When the run of values past the threshold that is still going began; None when there is none, or when nothing
    before it is known (a first reading fires nothing, as for the battery; nor does a run whose start slid out of the
    rows). A day's steps start at 0."""
    steps = spec["kind"] == "steps"
    start, known, last = None, steps, None
    for r in rows[-1:] if steps else rows:
        if "for_minutes" in spec and last is not None and r["start_at"] - last > GAP:
            start = None
        if not _past(spec, r["value"]):
            start, known = None, True
        elif start is None and known:
            start = r["start_at"]
        last = r["end_at"]
    return start
