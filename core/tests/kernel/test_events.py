import uuid

import pytest

from clark.kernel import events

pytestmark = pytest.mark.db


@pytest.fixture
async def agent(db):
    tag = uuid.uuid4().hex[:8]
    row = await db.insert("agents", {"slug": f"t-cev-{tag}", "name": "e", "enabled": False})
    yield row
    await db.delete("agents", id=row["id"])  # cascades to its triggers, events and messages


async def test_emit_twice_one_event(db, agent):
    trigger = await db.insert(
        "triggers",
        {"agent_id": agent["id"], "kind": "schedule", "spec": {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}},
    )
    first = await events.emit(db, trigger, dedup="2026-12-09T09:00:00+09:00", body="Schedule x: 9", payload={})
    again = await events.emit(db, trigger, dedup="2026-12-09T09:00:00+09:00", body="Schedule x: 9", payload={})
    assert first["dedup_key"] == f"schedule:{trigger['id']}:2026-12-09T09:00:00+09:00"
    assert first["trigger_id"] == trigger["id"] and first["source"] == "schedule"
    assert again is None
    assert len(await db.select("events", trigger_id=trigger["id"])) == 1


async def test_emit_drops_the_event_when_the_check_refuses(db, agent):
    trigger = await db.insert(
        "triggers",
        {"agent_id": agent["id"], "kind": "schedule", "spec": {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}},
    )

    async def never(db, trigger):
        return False

    assert await events.emit(db, trigger, dedup="x", body="B", payload={}, allowed=never) is None
    assert await db.select("events", trigger_id=trigger["id"]) == []


async def test_a_trigger_problem_goes_to_the_superior(db, agent):
    core = await db.core()
    boss = await db.insert("agents", {"slug": f"t-cev-{uuid.uuid4().hex[:8]}", "name": "b", "parent_id": core["id"]})
    try:
        await db.update("agents", {"parent_id": boss["id"]}, id=agent["id"])
        await events.tell(db, {"id": "t1", "kind": "manual", "agent_id": agent["id"]}, "it cannot deliver")
        (row,) = await db.select("messages", from_agent=agent["id"], kind="error")
        assert row["to_agent"] == boss["id"]
    finally:
        await db.delete("agents", id=boss["id"])
