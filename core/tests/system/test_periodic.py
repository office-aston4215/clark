import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from clark.kernel.proc import OncePerRun
from clark.system import periodic


class FakeDb:
    def __init__(self, heartbeats=None):
        self.heartbeats = heartbeats or []
        self.inserted, self.rpcs = [], []

    async def setting(self, key):
        return {"backup.at": "04:00"}[key]

    async def rpc(self, name, **args):
        self.rpcs.append(name)
        return datetime(2026, 12, 11, 12, 0).isoformat() if name == "db_now" else {}

    async def insert(self, table, row):
        self.inserted.append((table, row))
        return row

    async def core(self):
        return {"id": "core-id", "slug": "core"}

    async def select(self, table, **eq):
        if table == "heartbeats":
            return [h for h in self.heartbeats if all(h.get(k) == v for k, v in eq.items())]
        return []


# --- the backup timer


def test_next_backup_is_the_next_local_time():
    noon = datetime(2026, 12, 11, 12, 0)
    assert periodic.next_backup(noon, "04:00") == datetime(2026, 12, 12, 4, 0)
    assert periodic.next_backup(noon.replace(hour=3), "04:00") == datetime(2026, 12, 11, 4, 0)
    # a run just made
    assert periodic.next_backup(datetime(2026, 12, 11, 4, 0), "04:00") == datetime(2026, 12, 12, 4, 0)
    with pytest.raises(ValueError):
        periodic.next_backup(noon, "4am")


FRESH = {"kind": "backup", "id": "last", "at": datetime(2026, 12, 11, 4, 0).isoformat()}  # FakeDb's db_now is 12:00
STALE = {**FRESH, "at": datetime(2026, 12, 10, 11, 0).isoformat()}


async def _timer(monkeypatch, db, polls=2):
    """Runs the timer for `polls` polls at 12:00 (backup.at is 04:00); returns how many backups ran."""
    ran, n = [], [0]

    async def run_backup():
        ran.append(1)
        return 0

    async def sleep(seconds):
        n[0] += 1
        if n[0] >= polls:
            raise asyncio.CancelledError

    monkeypatch.setattr(periodic, "_run_backup", run_backup)
    with pytest.raises(asyncio.CancelledError):
        await periodic.backups(db, clock=lambda: datetime(2026, 12, 11, 12, 0), sleep=sleep)
    return len(ran)


@pytest.mark.parametrize("heartbeats", [[], [STALE]])
async def test_timer_makes_up_a_missed_backup_at_the_first_poll(monkeypatch, heartbeats):
    assert await _timer(monkeypatch, FakeDb(heartbeats=heartbeats)) == 1  # once, not at every poll


async def test_timer_does_not_catch_up_after_a_fresh_backup(monkeypatch):
    assert await _timer(monkeypatch, FakeDb(heartbeats=[FRESH])) == 0


async def test_fixed_setting_does_not_hide_a_later_failure(monkeypatch):
    class Db(FakeDb):
        at = "4am"

        async def setting(self, key):
            return self.at if key == "backup.at" else await super().setting(key)

    db, clock, polls = Db(heartbeats=[FRESH]), [datetime(2026, 12, 11, 12, 0)], [0]

    async def run_backup():
        return 1

    async def sleep(seconds):
        polls[0] += 1
        if polls[0] == 1:
            db.at = "12:30"  # fixed
        elif polls[0] == 2:
            clock[0] = datetime(2026, 12, 11, 12, 31)  # 12:30 passes
        else:
            raise asyncio.CancelledError

    monkeypatch.setattr(periodic, "_run_backup", run_backup)
    with pytest.raises(asyncio.CancelledError):
        await periodic.backups(db, clock=lambda: clock[0], sleep=sleep)
    bodies = [row["body"] for table, row in db.inserted if table == "messages"]
    assert len(bodies) == 2 and "backup.at" in bodies[0] and "daily backup failed" in bodies[1]


async def test_timer_runs_once_per_day_at_backup_at(monkeypatch):
    clock = [datetime(2026, 12, 11, 3, 59, 40)]
    ran = []

    async def run_backup():
        ran.append(clock[0])
        return 0

    async def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)
        if clock[0] > datetime(2026, 12, 12, 5, 0):
            raise asyncio.CancelledError

    monkeypatch.setattr(periodic, "_run_backup", run_backup)
    with pytest.raises(asyncio.CancelledError):
        await periodic.backups(FakeDb(heartbeats=[FRESH]), clock=lambda: clock[0], sleep=sleep)
    assert len(ran) == 2 and ran[0].date() == datetime(2026, 12, 11).date() and ran[0].hour == 4
    assert ran[1].date() == datetime(2026, 12, 12).date()


async def test_timer_reports_first_failure_once(monkeypatch):
    codes = iter([1, 1, 0, 1])

    async def run_backup():
        return next(codes)

    monkeypatch.setattr(periodic, "_run_backup", run_backup)
    db, once = FakeDb(), OncePerRun()
    for _ in range(2):
        await periodic.backup(db, once)
    reports = [row for table, row in db.inserted if table == "messages"]
    assert len(reports) == 1 and reports[0]["kind"] == "error" and reports[0]["to_agent"] == "core-id"
    assert "backup" in reports[0]["body"].lower() and "backup.log" in reports[0]["body"]
    await periodic.backup(db, once)  # a success ends the run of failures (the heartbeat is the backup run's own write)
    await periodic.backup(db, once)
    assert len([1 for table, _ in db.inserted if table == "messages"]) == 2  # the next run of failures is told again


# --- retention


async def test_history_is_pruned_once_a_day_beside_the_hourly_prune(monkeypatch):
    db, passes, clock = FakeDb(), [0], [1000.0]

    async def sleep(seconds):
        clock[0] += seconds
        passes[0] += 1
        if passes[0] == 25:  # a day and an hour of passes
            raise asyncio.CancelledError

    monkeypatch.setattr(periodic, "prune_ingest", lambda: None)
    with pytest.raises(asyncio.CancelledError):
        await periodic.maintenance(db, clock=lambda: clock[0], sleep=sleep)
    assert db.rpcs.count("phone_notifications_prune") == 25
    assert db.rpcs.count("history_prune") == 2  # at the start and a day later


async def test_failed_history_prune_is_tried_at_the_next_pass(monkeypatch):
    class Db(FakeDb):
        async def rpc(self, name, **args):
            if name == "history_prune" and self.rpcs.count(name) == 0:
                self.rpcs.append(name)
                raise RuntimeError("db down")
            return await super().rpc(name, **args)

    db, passes = Db(), [0]

    async def sleep(seconds):
        passes[0] += 1
        if passes[0] == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(periodic, "prune_ingest", lambda: None)
    with pytest.raises(asyncio.CancelledError):
        await periodic.maintenance(db, sleep=sleep)
    assert db.rpcs.count("history_prune") == 2


# --- the event backlog sweep


@pytest.mark.db
async def test_backlog_reported_once_per_backlog(db):
    agent = await db.insert("agents", {"slug": f"t-backlog-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
    core = await db.core()
    try:

        async def reports():
            return await db.select("messages", from_agent=agent["id"], to_agent=core["id"])

        for _ in range(periodic.EVENT_BACKLOG_REPORT + 1):
            await db.insert(
                "events", {"agent_id": agent["id"], "source": "t", "body": "b", "dedup_key": str(uuid.uuid4())}
            )
        await periodic.sweep_backlogs(db)
        (report,) = await reports()
        assert report["kind"] == "error"
        assert report["body"] == f"Agent {agent['slug']} has 51 events no task has taken yet; they wait until it runs."
        await periodic.sweep_backlogs(db)
        assert len(await reports()) == 1
    finally:
        await db.delete("agents", id=agent["id"])  # cascades to its events and messages


@pytest.mark.db
async def test_backlog_reported_to_the_superior(db):
    core = await db.core()
    boss, member = [
        await db.insert(
            "agents",
            {"slug": f"t-backlog-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": True, "parent_id": core["id"]},
        )
        for _ in range(2)
    ]
    try:
        await db.update("agents", {"parent_id": boss["id"]}, id=member["id"])
        for _ in range(periodic.EVENT_BACKLOG_REPORT + 1):
            await db.insert(
                "events", {"agent_id": member["id"], "source": "t", "body": "b", "dedup_key": str(uuid.uuid4())}
            )
        await periodic.sweep_backlogs(db)
        (report,) = await db.select("messages", from_agent=member["id"])
        assert report["to_agent"] == boss["id"] and report["kind"] == "error"
    finally:
        await db.delete("agents", id=member["id"])  # cascades to its events and messages
        await db.delete("agents", id=boss["id"])
