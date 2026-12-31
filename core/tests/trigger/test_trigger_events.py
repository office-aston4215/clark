import uuid
from datetime import datetime, timedelta

import pytest

from clark.common.testing import made_since
from clark.trigger import events
from clark.trigger.loops import phones, tick

pytestmark = pytest.mark.db
EMAIL = f"t-{uuid.uuid4().hex[:8]}@example.com"


@pytest.fixture
async def agent(db):
    tag = uuid.uuid4().hex[:8]
    row = await db.insert("agents", {"slug": f"t-ev-{tag}", "name": "e", "enabled": False})
    yield row
    await db.delete("agents", id=row["id"])  # cascades to its triggers, events and messages


async def schedule(db, agent, spec):
    return await db.insert("triggers", {"agent_id": agent["id"], "kind": "schedule", "spec": spec})


async def test_emit_without_account_permission_reports_once(db, agent):
    core = await db.core()
    trigger = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "gmail", "spec": {"account": EMAIL, "label": "INBOX"}}
    )
    for n in range(2):
        (trigger,) = await db.select("triggers", id=trigger["id"])  # the loop reads rows fresh on every wake
        assert await events.emit(db, trigger, dedup=f"m{n}", body="Mail", payload={}) is None
    assert await db.select("events", trigger_id=trigger["id"]) == []
    errors = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
    assert len(errors) == 1 and trigger["id"] in errors[0]["body"] and EMAIL in errors[0]["body"]
    (row,) = await db.select("triggers", id=trigger["id"])
    assert row["problem"]
    await events.solved(db, row)
    assert (await db.select("triggers", id=trigger["id"]))[0]["problem"] is None


async def test_two_emits_on_one_dict_report_once(db, agent):
    core = await db.core()
    trigger = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "calendar", "spec": {"account": EMAIL, "calendar": "primary"}}
    )
    for n in range(2):  # one sync emits every changed event with the same row
        assert await events.emit(db, trigger, dedup=f"e{n}", body="Calendar", payload={}) is None
    errors = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
    assert len(errors) == 1
    assert trigger["problem"].startswith(events.PERMISSION_PROBLEM)
    await events.solved(db, trigger)
    assert trigger["problem"] is None


async def test_emit_refuses_a_string_google_accounts(db, agent):
    await db.update("agents", {"permissions": {"google_accounts": EMAIL}}, id=agent["id"])  # a string, not a list
    trigger = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "gmail", "spec": {"account": EMAIL, "label": "INBOX"}}
    )
    assert await events.emit(db, trigger, dedup="m0", body="Mail", payload={}) is None
    assert await db.select("events", trigger_id=trigger["id"]) == []


async def test_tick_emits_missed_runs_and_stores_cursor(db, agent):
    trigger = await schedule(db, agent, {"cron": "0 * * * *", "timezone": "Asia/Seoul"})
    created = datetime.fromisoformat(trigger["created_at"])
    now = created + timedelta(hours=3)
    await tick(db, now, agent_id=agent["id"])
    (event,) = await db.select("events", trigger_id=trigger["id"])
    assert event["body"].startswith(f"Schedule {trigger['id']}: 3 runs missed")
    (row,) = await db.select("triggers", id=trigger["id"])
    assert datetime.fromisoformat(row["cursor"]["last_slot"]) <= now
    await tick(db, now, agent_id=agent["id"])  # nothing new is due
    assert len(await db.select("events", trigger_id=trigger["id"])) == 1


async def test_reenabled_schedule_skips_the_disabled_period(db, agent):
    """D-AR: enabling again starts a cron after now and makes a passed `at` done."""
    zone = {"timezone": "Asia/Seoul"}
    start = datetime.fromisoformat(await made_since(db))
    past, soon = (start - timedelta(hours=3)).isoformat(), (start + timedelta(hours=1)).isoformat()

    async def disabled(spec, cursor):
        row = {
            "agent_id": agent["id"],
            "kind": "schedule",
            "spec": spec,
            "cursor": cursor,
            "enabled": False,
            "problem": "x",
        }
        return await db.insert("triggers", row)

    cron = await disabled({"cron": "* * * * *", **zone}, {"last_slot": past})  # disabled three hours ago
    gone = await disabled({"at": past, **zone}, {})
    later = await disabled({"at": soon, **zone}, {})

    for row in (cron, gone, later):
        await db.update("triggers", {"enabled": True}, id=row["id"])
    (cron,) = await db.select("triggers", id=cron["id"])
    assert cron["problem"] is None
    enabled_at = datetime.fromisoformat(cron["cursor"]["last_slot"])
    assert enabled_at >= start  # the enable's own time, not the creation or the disabled period
    assert (await db.select("triggers", id=gone["id"]))[0]["cursor"] == {"done": True}
    assert (await db.select("triggers", id=later["id"]))[0]["cursor"] == {}

    await tick(db, enabled_at, agent_id=agent["id"])
    assert await db.select("events", agent_id=agent["id"]) == []  # nothing from the disabled period
    await tick(db, datetime.fromisoformat(soon) + timedelta(minutes=1), agent_id=agent["id"])
    fired = {e["trigger_id"] for e in await db.select("events", agent_id=agent["id"])}
    assert fired == {cron["id"], later["id"]}  # what comes after the enable does fire


async def test_a_notification_trigger_without_a_phone_says_so(db, agent):
    """Its only phone was removed: no message will ever come to report it on, so the loop looks."""
    core = await db.core()
    phone = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "Phone", "platform": "android"})
    try:
        await db.update("agents", {"permissions": {"devices": [phone["id"]]}}, id=agent["id"])
        trigger = await db.insert("triggers", {"agent_id": agent["id"], "kind": "notification", "spec": {"app": "*"}})

        async def problem():
            await phones(db, agent_id=agent["id"])
            return (await db.select("triggers", id=trigger["id"]))[0]["problem"]

        assert await problem() is None
        await db.delete("devices", id=phone["id"])  # the Agent's permissions still list it
        assert (await problem()).startswith(events.PERMISSION_PROBLEM)
        await problem()
        errors = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
        assert len(errors) == 1 and trigger["id"] in errors[0]["body"]
        await db.insert("devices", {"id": phone["id"], "name": "Phone", "platform": "windows"})
        assert await problem()  # a computer shows no phone notification
        await db.update("devices", {"platform": "wear"}, id=phone["id"])
        assert await problem() is None
    finally:
        await db.delete("devices", id=phone["id"])
