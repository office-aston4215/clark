"""The `health` triggers over an in-memory database; one pass over the real one is in test_server.py."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from clark.device_link import health
from clark.device_link.server import Link
from clark.protocol.contracts import Health, HealthSample

HR = {"kind": "heart_rate", "above": 120}


class FakeDb:
    """`rows` are (minutes ago, value) of one kind, or whole rows."""

    def __init__(self, *specs, allowed: object = True):
        made = datetime.now(UTC) - timedelta(days=9)
        self.triggers = [
            {
                "id": f"t{i}",
                "agent_id": "a",
                "kind": "health",
                "enabled": True,
                "spec": s,
                "cursor": {},
                "problem": None,
                "created_at": made,
            }
            for i, s in enumerate(specs)
        ]
        self.agents = [{"id": "a", "permissions": {"health": allowed}}]
        self.health_samples, self.events, self.messages, self.read = [], [], [], []

    def add(self, ago, value, kind="heart_rate", source="watch", length=5):
        start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=ago)
        found = next(
            (
                r
                for r in self.health_samples
                if (r["kind"], r["source"]) == (kind, source) and abs(r["start_at"] - start) < timedelta(seconds=30)
            ),
            None,
        )
        if found:
            found["value"] = value
            return
        self.health_samples.append(
            {
                "kind": kind,
                "start_at": start,
                "end_at": start + timedelta(minutes=length),
                "value": value,
                "low": None,
                "high": None,
                "source": source,
            }
        )

    async def select(self, table, *, gt=None, columns="*", **eq):
        self.read.append(table)
        rows = [
            r
            for r in getattr(self, table)
            if all(r[k] == v for k, v in eq.items())
            and all(r[k] > datetime.fromisoformat(v) for k, v in (gt or {}).items())
        ]
        return [{k: v.isoformat() if isinstance(v, datetime) else v for k, v in r.items()} for r in rows]

    async def insert_new(self, table, row, key):
        if any(e[key] == row[key] for e in self.events):
            return None
        self.events.append({**row, "created_at": datetime.now(UTC)})
        return row

    async def rpc(self, name, **kw):
        return {"outcome": "applied"}

    async def core(self):
        return {"id": "core"}

    async def superior(self, agent_id):
        return "core"

    async def insert(self, table, row):
        getattr(self, table).append(row)

    async def update(self, table, values, *, id):
        next(r for r in getattr(self, table) if r["id"] == id).update(values)


async def test_a_crossing_fires_once_in_clarks_own_words():
    db = FakeDb(HR)
    db.add(15, 90)
    await health.fire(db, {"heart_rate"})
    assert db.events == []
    for ago, value in ((10, 137.25), (5, 141.5)):
        db.add(ago, value)
        await health.fire(db, {"heart_rate"})
        await health.fire(db, {"heart_rate"})
    (event,) = db.events
    assert event["body"].startswith("Health: heart_rate is above 120, measured at 20")
    assert (event["agent_id"], event["source"]) == ("a", "health")
    assert "137" not in str(event) and "141.5" not in str(event)  # "Delete all health data" could not delete it there


async def test_no_health_trigger_for_the_kind_reads_no_sample():
    for db in (FakeDb(), FakeDb({"kind": "steps", "above": 10})):
        await health.fire(db, {"heart_rate"})
        assert db.read == ["triggers"]


@pytest.mark.parametrize("allowed", [False, "true", None])
async def test_an_agent_without_the_permission_gets_no_event(allowed):
    db = FakeDb(HR, allowed=allowed)
    db.add(10, 90)
    db.add(5, 130)
    await health.fire(db, {"heart_rate"})
    db.agents = []  # the Agent is gone
    await health.fire(db, {"heart_rate"})
    assert db.events == []


async def test_a_late_sync_and_a_clock_ahead_fire_nothing():
    db = FakeDb(HR)
    db.add(80, 90)
    db.add(75, 130)  # ended 70 minutes ago
    await health.fire(db, {"heart_rate"})
    db.add(-300, 140)  # five hours ahead
    await health.fire(db, {"heart_rate"})
    assert db.events == []


async def test_for_minutes_waits():
    db = FakeDb({**HR, "for_minutes": 10})
    db.add(15, 90)
    db.add(10, 130)
    await health.fire(db, {"heart_rate"})
    assert db.events == []
    db.add(5, 130)
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1


async def test_a_run_that_leaves_the_window_does_not_fire_again():
    db = FakeDb(HR)
    day = 24 * 60
    for ago in range(day - 5, 0, -5):
        db.add(ago, 130)
    db.add(day + 5, 90)  # just outside: the run's start is unknown now
    await health.fire(db, {"heart_rate"})
    assert db.events == []


async def test_minutes_filled_in_later_do_not_repeat_the_run():
    db = FakeDb(HR)
    for ago, value in ((60, 90), (20, 130), (15, 130)):
        db.add(ago, value)
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1
    for ago in range(55, 20, -5):  # Health Connect: it was high 35 minutes before the watch said so
        db.add(ago, 130, source="health_connect")
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1


async def test_a_pause_in_a_run_is_no_new_crossing():
    db = FakeDb({**HR, "for_minutes": 10})
    for ago, value in ((70, 90), (65, 130), (60, 130), (55, 130)):
        db.add(ago, value)
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1
    for ago in (10, 5):  # the watch was off for 40 minutes
        db.add(ago, 130)
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1
    for ago, value in ((40, 90), (35, 90)):  # it was below meanwhile: a second run
        db.add(ago, value)
    await health.fire(db, {"heart_rate"})
    assert len(db.events) == 2


async def test_a_short_waking_is_a_change_of_its_own():
    db = FakeDb({"kind": "sleep", "value": "asleep"})
    for ago, value in ((30, 0), (9, 1), (6, 0), (3, 1)):
        db.add(ago, value, "asleep", length=0)
        await health.fire(db, {"asleep"})
    assert len(db.events) == 2


@pytest.mark.parametrize("since", ["created_at", "enabled_at"])
async def test_a_run_already_going_waits_for_the_next_crossing(since):
    db = FakeDb(HR)
    made = datetime.now(UTC) - timedelta(minutes=22)
    if since == "created_at":
        db.triggers[0]["created_at"] = made
    else:
        db.triggers[0]["cursor"] = {"enabled_at": made.isoformat()}
    for ago, value in ((30, 90), (25, 130), (20, 130)):
        db.add(ago, value)
        await health.fire(db, {"heart_rate"})
    assert db.events == []
    for ago, value in ((15, 90), (10, 130)):
        db.add(ago, value)
        await health.fire(db, {"heart_rate"})
    assert len(db.events) == 1


async def test_steps_already_past_count_at_once():
    db = FakeDb({"kind": "steps", "above": 10000})
    db.triggers[0]["created_at"] = datetime.now(UTC)
    db.add(300, 10500, "steps", length=299)
    await health.fire(db, {"steps"})
    assert len(db.events) == 1


async def test_a_crossing_moved_by_a_bucket_is_the_same():
    db = FakeDb(HR)
    for ago, value in ((20, 90), (15, 90), (10, 121), (5, 125)):
        db.add(ago, value)
    await health.fire(db, {"heart_rate"})
    for ago, value in ((10, 118), (15, 122)):  # Health Connect: the crossing is 5 minutes later, then 5 earlier
        db.add(ago, value, source="health_connect")
        await health.fire(db, {"heart_rate"})
        db.add(10, 123, source="health_connect")
    assert len(db.events) == 1


async def test_steps_fire_once_a_day_and_sleep_on_the_change():
    db = FakeDb(
        {"kind": "steps", "above": 10000}, {"kind": "sleep", "value": "asleep"}, {"kind": "sleep", "value": "awake"}
    )
    db.add(300, 9000, "steps", length=299)
    db.add(100, 0, "asleep", length=0)
    await health.fire(db, {"steps", "asleep"})
    assert db.events == []
    db.add(300, 10500, "steps")
    db.add(1, 1, "asleep", length=0)
    await health.fire(db, {"steps", "asleep"})
    await health.fire(db, {"steps", "asleep"})
    assert [e["body"].split(", measured")[0] for e in db.events] == [
        "Health: steps is above 10000",
        "Health: the owner is asleep",
    ]


async def batch(db, stored: int = 0) -> list[int]:
    link, ws, acks = Link(db), object(), []
    link.last_seq[ws], link.queues[ws] = stored, str(uuid.uuid4())

    async def send(ws, message):
        acks.append(message.seq)

    link._send = send
    now = datetime.now(UTC)
    sample = HealthSample(kind="heart_rate", start=now, end=now, value=130, id="x")
    await link._queued(ws, "device", Health(seq=1, samples=[sample], removed=[]))
    return acks


async def test_a_bad_trigger_is_reported_once_and_stops_neither_the_ack_nor_the_others(caplog):
    db = FakeDb({"kind": "heart_rate"}, {}, HR)  # two rows no `create` would write
    db.add(10, 90)
    db.add(5, 131)
    with caplog.at_level(logging.DEBUG):
        assert await batch(db) == [1] and await batch(db) == [1]
    assert [e["trigger_id"] for e in db.events] == ["t2"]
    assert [t["problem"] for t in db.triggers] == ["The health check failed (KeyError)."] * 2 + [None]
    assert len(db.messages) == 2 and "131" not in caplog.text + str(db.messages)
    db.triggers[0]["spec"] = HR
    await batch(db)
    assert db.triggers[0]["problem"] is None


async def test_a_problem_that_cannot_be_reported_keeps_the_ack(caplog):
    db = FakeDb({})

    async def insert(table, row):  # the Agent went meanwhile
        raise ValueError("a row with 131")

    db.insert = insert
    assert await batch(db) == [1]
    assert "health trigger t0" in caplog.text and "131" not in caplog.text


async def test_a_message_stored_before_a_crash_still_fires():
    db = FakeDb(HR)
    db.add(10, 90)
    db.add(5, 131)
    assert await batch(db, stored=1) == [1] and len(db.events) == 1


async def test_a_database_that_is_away_is_left_to_the_retry():
    db = FakeDb(HR)
    db.add(10, 90)
    db.add(5, 131)
    real, down = db.insert_new, [True]

    async def insert_new(*args):
        if down:
            down.clear()
            raise httpx.ConnectError("down")
        return await real(*args)

    db.insert_new = insert_new
    with pytest.raises(httpx.ConnectError):  # `_write_all` tries the whole message again: nothing was acknowledged
        await batch(db)
    assert await batch(db) == [1] and len(db.events) == 1
