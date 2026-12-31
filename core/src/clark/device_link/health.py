"""Fires the `health` triggers when new samples were stored. The event is Clark's own text with the kind, the threshold
and the time: no device text, and never the measured value, which "Delete all health data" could not delete there."""

import logging
from datetime import UTC, datetime, timedelta

import httpx

from clark.kernel import health
from clark.kernel.events import emit, problem, solved
from clark.kernel.permissions import health_allowed

log = logging.getLogger("clark.device_link")

STALE = timedelta(minutes=60)  # a late sync must not wake the owner about this morning
AHEAD = timedelta(minutes=5)  # a sample further ahead of this PC's clock is ignored (a wrong device clock)
SAME = timedelta(minutes=10)  # two heart-rate buckets: a crossing this little after a sent one is that one, corrected
WINDOW = {"heart_rate": timedelta(days=1)}  # how far back a crossing is looked for
SLOW = timedelta(days=30)  # what is measured by hand
PROBLEM = "The health check failed"  # the start of every problem text written here


async def _allowed(db, trigger: dict) -> bool:
    rows = await db.select("agents", id=trigger["agent_id"])
    return bool(rows) and health_allowed(rows[0])


async def fire(db, kinds: set[str]) -> None:
    """`kinds`: the stored kinds that just changed. Run again for the same samples it adds nothing. A trigger that fails
    (a bad row) is reported (D-R) and holds up neither the others nor the device's ack; a database that does not answer
    is the caller's, which tries the whole message again."""
    now = datetime.now(UTC)
    for trigger in await db.select("triggers", kind="health", enabled=True):
        try:
            kind = "asleep" if trigger["spec"]["kind"] == "sleep" else trigger["spec"]["kind"]
            if kind not in kinds:
                continue
            await _fire(db, trigger, kind, now)
            if (trigger["problem"] or "").startswith(PROBLEM):
                await solved(db, trigger)
        except (OSError, httpx.TransportError):
            raise
        except Exception as e:  # noqa: BLE001 - reported by its type: a database error's text can hold a row
            await _report(db, trigger, type(e).__name__)


async def _report(db, trigger: dict, why: str) -> None:
    try:
        await problem(db, trigger, f"{PROBLEM} ({why}).", same=PROBLEM)
    except (OSError, httpx.TransportError):
        raise
    except Exception as e:  # noqa: BLE001 - the Agent went meanwhile, say: the ack must still go out
        log.error("health trigger %s failed (%s) and was not reported (%s)", trigger["id"], why, type(e).__name__)


async def _fire(db, trigger: dict, kind: str, now: datetime) -> None:
    spec = trigger["spec"]
    lasting = timedelta(minutes=spec.get("for_minutes", 0))
    rows = [
        r for r in await health.load(db, kind, now - WINDOW.get(kind, SLOW) - lasting) if r["end_at"] <= now + AHEAD
    ]
    start = health.run_start(rows, spec)
    if start is None or now - rows[-1]["end_at"] > STALE or rows[-1]["end_at"] - start < lasting:
        return
    # What names the run: a pause in the samples starts `for_minutes` again, but is no new crossing.
    crossing = health.run_start(rows, {k: v for k, v in spec.items() if k != "for_minutes"})
    assert crossing is not None  # at or before `start`
    # A run already going when the trigger was made or enabled again (D-AR) does not fire. Its crossing is the start of
    # a bucket, so one later in the bucket the trigger was made in counts as before it: rather silent than about the
    # past.
    since = datetime.fromisoformat(trigger["cursor"].get("enabled_at") or trigger["created_at"])
    if kind != "steps" and crossing <= since:
        return
    # An event sent at or after this crossing told of this run: the other source filled in earlier minutes since.
    # ponytail: a correction that moves a crossing more than SAME later fires again, and a real second heart-rate
    # crossing within SAME of a sent one fires nothing; keep the sent run's end in the cursor if either matters.
    after = crossing - (SAME if kind == "heart_rate" else timedelta(0))
    sent = await db.select(
        "events", columns="payload", trigger_id=trigger["id"], gt={"created_at": (after - STALE).isoformat()}
    )
    if any(datetime.fromisoformat(e["payload"]["start"]) >= after for e in sent):
        return
    if kind == "asleep":
        said = f"the owner is {spec['value']}"
    else:
        limit = "above" if "above" in spec else "below"
        said = f"{kind} is {limit} {spec[limit]:g}"
    at = rows[-1]["end_at"].isoformat()
    await emit(
        db,
        trigger,
        dedup=crossing.isoformat(),
        body=f"Health: {said}, measured at {at}",
        allowed=_allowed,
        payload={"kind": spec["kind"], "start": crossing.isoformat(), "at": at},
    )
