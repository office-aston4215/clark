"""The feed and its ops against the real tables (marker db): chat, reports, approvals, talk and
the emergency stop."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.protocol import ui
from clark.ui_api import feed, ops

pytestmark = pytest.mark.db
WINDOWS = ops.Caller(str(uuid.uuid4()), "windows")


async def call(db, op: str, caller: ops.Caller = WINDOWS, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), caller)


@pytest.fixture
async def agent(db):
    slug = f"t-ui-{uuid.uuid4().hex[:8]}"
    row = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    yield row
    await db.delete("agents", id=row["id"])


async def approval(db, agent: dict, summary: str) -> dict:
    task = await db.insert("tasks", {"agent_id": agent["id"], "title": "t"})
    return await db.insert(
        "approvals",
        {"agent_id": agent["id"], "task_id": task["id"], "tool": "bash", "args": {"command": "ls"}, "summary": summary},
    )


async def test_chat_send_reaches_core_and_the_feed(db):
    body = f"ui test {uuid.uuid4().hex}"
    id = str(uuid.uuid4())
    sent = await call(db, "chat.send", id=id, body=body)
    assert sent.ok and sent.data == {"id": id}
    core = await db.core()
    try:
        assert (await call(db, "chat.send", id=id, body=body)).data == {"id": id}  # its answer was lost: sent again
        assert len(await db.select("messages", to_agent=core["id"], body=body)) == 1
        item = next(i for i in await feed.items(db) if i["kind"] == "message" and i["body"] == body)
        assert (item["from"], item["read"], item["id"]) == ("owner", False, id)  # the app swaps its copy by id
        assert (await call(db, "chat.send", id=id, body="")).code == "invalid"
        said = await db.insert("messages", {"from_agent": core["id"], "body": body, "label": "report"})
        taken = await call(db, "chat.send", id=said["id"], body=body)
        await db.delete("message_content", id=said["id"])
        assert taken.code == "refused"  # that id is not one of the owner's messages
    finally:
        for row in await db.select("messages", to_agent=core["id"], body=body):
            await db.delete("message_content", id=row["id"])


async def test_chat_stop_stamps_what_cores_wake_reads(db):
    """`chat.stop` reaches Core's scheduler, another process, through the stamp its wake returns."""
    core = await db.core()
    before = (await db.rpc("agent_wake", p_agent=core["id"]))["core_stop"]
    assert (await call(db, "chat.stop")).data == {}
    after = (await db.rpc("agent_wake", p_agent=core["id"]))["core_stop"]
    assert after is not None and after != before


async def test_older_pages_go_back_without_overlap(db):
    core = await db.core()
    made = [await db.insert("messages", {"to_agent": core["id"], "body": f"page {n}"}) for n in range(3)]
    try:
        newest = await feed.items(db, limit=2)
        assert [i["id"] for i in newest if i["kind"] == "message"] == [made[2]["id"], made[1]["id"]]
        older = await call(db, "feed.older", before=newest[-1]["at"], limit=1)
        assert [i["id"] for i in older.data["items"] if i["kind"] == "message"] == [made[0]["id"]]
    finally:
        for row in made:
            await db.delete("message_content", id=row["id"])


async def test_reports_read_marks_up_to_through(db):
    core = await db.core()
    first = await db.insert("messages", {"from_agent": core["id"], "body": "[Report] one", "label": "report"})
    second = await db.insert("messages", {"from_agent": core["id"], "body": "[Report] two", "label": "report"})
    try:
        assert (await call(db, "reports.read", through=first["created_at"])).ok
        rows = {r["id"]: r for r in await db.select("messages", in_={"id": [first["id"], second["id"]]})}
        assert rows[first["id"]]["read_at"] is not None and rows[second["id"]]["read_at"] is None
    finally:
        for row in (first, second):
            await db.delete("message_content", id=row["id"])


async def test_approvals_are_decided_with_the_callers_platform(db, agent):
    first = await approval(db, agent, "bash: ls")
    second = await approval(db, agent, "bash: pwd")
    state = await feed.state(db)
    assert {first["id"], second["id"]} <= {a["id"] for a in state["approvals"]}
    assert (await call(db, "approval.decide", id=first["id"], approve=True)).ok
    assert (await call(db, "approval.decide", ops.Caller("x", "android"), id=second["id"], approve=False)).ok
    rows = {r["id"]: r for r in await db.select("approvals", agent_id=agent["id"])}
    assert (rows[first["id"]]["state"], rows[first["id"]]["decided_via"]) == ("approved", "windows")
    assert (rows[second["id"]]["state"], rows[second["id"]]["decided_via"]) == ("denied", "android")
    again = await call(db, "approval.decide", id=first["id"], approve=True)
    assert again.code == "refused" and "is not pending" in again.message
    third = await approval(db, agent, "bash: id")
    unknown = await call(db, "approval.decide", ops.Caller("x", None), id=third["id"], approve=True)
    assert unknown.code == "refused" and "not signed in as a device" in unknown.message
    assert (await db.select("approvals", id=third["id"]))[0]["state"] == "pending"


async def test_estop_set_and_a_stale_clear(db):
    before = (await db.select("system_state", id=1))[0]
    now = datetime.now(UTC)
    try:
        assert (await call(db, "estop.set", on=True, at=now.isoformat())).data == {"applied": True, "on": True}
        assert (await feed.state(db))["emergency_stop"] is True
        stale = await call(db, "estop.set", on=False, at=(now - timedelta(minutes=1)).isoformat())
        assert stale.data == {"applied": False, "on": True}  # older than the stop it would clear
        assert (await call(db, "estop.set", on=False, at=(now + timedelta(seconds=1)).isoformat())).data["applied"]
        assert (await feed.state(db))["emergency_stop"] is False
    finally:
        await db.update(
            "system_state", {k: before[k] for k in ("emergency_stop", "device_stop_at", "stop_set_at")}, id=1
        )


async def test_the_feed_says_what_core_does(db):
    core = await db.core()
    beat = {"kind": "process", "id": f"agent:{core['slug']}"}
    before = await db.select("heartbeats", **beat)
    stop = (await db.select("system_state", id=1))[0]["emergency_stop"]
    asked = await db.insert("messages", {"to_agent": core["id"], "body": "what is on today?"})

    async def says():
        return (await feed.state(db))["core"]

    try:
        await db.update("system_state", {"emergency_stop": False}, id=1)
        await db.delete("heartbeats", **beat)
        assert await says() == {"state": "down", "working": False, "answering": False, "tool": None}
        await db.upsert("heartbeats", {**beat, "at": "now"})
        assert await says() == {"state": "up", "working": False, "answering": False, "tool": None}
        own = await db.insert("tasks", {"agent_id": core["id"], "title": "own", "state": "running"})
        assert await says() == {"state": "up", "working": True, "answering": False, "tool": None}
        task = await db.insert(
            "tasks", {"agent_id": core["id"], "title": "asked", "state": "running", "origin_message_id": asked["id"]}
        )
        assert await says() == {"state": "up", "working": True, "answering": True, "tool": None}
        session = await db.insert(
            "sessions", {"agent_id": core["id"], "provider": "p", "model": "m", "state": "active"}
        )
        for tool, of in (("web_search", task), ("bash", own)):  # `own` is not the owner's message
            await db.insert(
                "tool_calls", {"session_id": session["id"], "task_id": of["id"], "tool": tool, "effect": False}
            )
        assert (await says())["tool"] == "web_search"
        await db.update("tool_calls", {"finished_at": "now"}, session_id=session["id"], tool="web_search")
        assert (await says())["tool"] is None
        await db.update("system_state", {"emergency_stop": True}, id=1)
        assert (await says())["state"] == "stopped"
    finally:
        await db.update("system_state", {"emergency_stop": stop}, id=1)
        await db.delete("sessions", id=session["id"])  # its tool calls go with it
        await db.delete("tasks", id=own["id"])
        await db.delete("tasks", origin_message_id=asked["id"])
        await db.delete("message_content", id=asked["id"])
        if before:
            await db.upsert("heartbeats", before[0])
        else:
            await db.delete("heartbeats", **beat)


async def test_talk_says_what_came_of_it(db, monkeypatch):
    """The op waits for what `voice` wrote; with no `voice` it says so and leaves nothing that opens later."""

    async def voice(result):
        while not (rows := await db.select("talk_requests", device_id=device["id"], is_null=("handled_at",))):
            await asyncio.sleep(0.05)
        await db.update("talk_requests", {"handled_at": "now", "result": result}, id=rows[0]["id"])

    async def ask(result, **args):
        answering = asyncio.create_task(voice(result))
        out = await call(db, "talk", device=device["id"], **args)
        await answering
        return out

    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "ui-talk-test", "platform": "android"})
    try:
        refused = await call(db, "talk", device=device["id"])
        assert refused.code == "refused" and "not connected" in refused.message
        assert (await call(db, "talk", device=str(uuid.uuid4()))).code == "not_found"
        assert (await ask(None, end=True)).ok  # an end is always passed on
        await db.update("devices", {"connected_at": "now"}, id=device["id"])
        assert (await ask("opened")).ok
        assert "voice" in (await ask("offline")).message
        assert "did not start" in (await ask("failed")).message
        monkeypatch.setattr(feed, "TALK_SECONDS", 0.3)
        assert "did not answer" in (await call(db, "talk", device=device["id"])).message
        assert await db.select("talk_requests", device_id=device["id"], is_null=("handled_at",)) == []
    finally:
        await db.delete("devices", id=device["id"])


def test_a_runaway_body_is_cut_in_the_feed():
    m = {
        "id": "m",
        "created_at": "t",
        "from_agent": "c",
        "label": None,
        "priority": "normal",
        "kind": "message",
        "body": "x" * (feed.BODY_CHARS + 10),
        "streaming": False,
        "spoken": False,
        "read_at": None,
        "unheard": False,
    }
    assert len(feed._message(m, "c")["body"]) == feed.BODY_CHARS + 1
