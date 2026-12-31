import asyncio
import functools
import uuid
from dataclasses import replace
from types import SimpleNamespace

import agent_rows
import pytest
from ledger_helpers import open_one
from test_task_run import (
    FakeChain,
    _bare,
    closes,
    executor,
    no_rows,
    running,
    settled,
    until,
)

from clark.agent import approvals
from clark.agent.ledger import LeaseLost, Ledger
from clark.agent.run.core_run import cancel_once
from clark.agent.tools import tools_for
from clark.kernel import permissions
from clark.kernel.tool_result import ToolResult
from clark.kernel.toolspec import ToolSpec
from clark.providers import claude_sdk
from clark.providers.base import TextDelta, TurnEnd, run_tool

agents = agent_rows.agents  # the fixture, shared


def spec(name="message_send", **kw):
    schema = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}

    async def handler(args):
        return f"ran {args['x']}"

    return ToolSpec(name, "d", schema, handler, effect=True, **kw)


class RecordingDb:
    def __init__(self):
        self.rows = []

    async def insert(self, table, row):
        self.rows.append((table, row))
        return {"id": "a1", **row}


def ctx(db):
    return SimpleNamespace(db=db, task_id=lambda: "t1", session_id=lambda: "s1")


def test_permission_name_reads_the_spec():
    assert approvals.permission_name(spec("bash")) == "bash"
    mcp = spec("mcp__srv__tool", permission="mcp.srv.tool")  # F9: never inverted from the SDK-safe name
    assert approvals.permission_name(mcp) == "mcp.srv.tool"


def test_summary_is_one_printable_line():
    line = approvals.summary("bash", {"command": "echo a\nrm \x1b[31m x"})
    assert line.startswith("bash: ") and "\n" not in line and "\x1b" not in line


def test_permissions_accepts_a_list_of_strings_only():
    assert permissions.validate({"approval": ["bash"]}) == {"approval": ["bash"]}
    for bad in ("bash", [1], {"bash": True}):
        with pytest.raises(permissions.PermissionsError, match="approval"):
            permissions.validate({"approval": bad})


async def test_gate_marks_listed_specs_and_stores_validated_args():
    db = RecordingDb()
    gated = approvals.gate(
        {"id": "ag", "permissions": {"approval": ["message_send"]}}, [spec("message_send"), spec("other")], ctx(db)
    )
    first, second = gated
    assert first.approval and not second.approval
    assert (await first.handler({"x": "hi"})).text == approvals.APPROVAL_WAIT.format(
        summary=approvals.summary("message_send", {"x": "hi"})
    )
    ((table, row),) = db.rows
    assert table == "approvals" and row["args"] == {"x": "hi"} and row["task_id"] == "t1" and row["agent_id"] == "ag"
    with pytest.raises(ValueError, match="x"):  # missing required argument: nothing is stored
        await first.handler({})
    assert len(db.rows) == 1
    assert await first.direct({"x": "hi"}) == "ran hi"  # the ungated handler, for run_decided


async def test_sdk_bash_replaced_when_listed(monkeypatch):
    seen = []

    class FakeClient:
        def __init__(self, options):
            seen.append(options)

        async def connect(self):
            pass

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", FakeClient)
    row = {"id": "ag", "permissions": {"bash": True, "approval": ["bash"], "memory": "none"}, "workspace": "ws"}
    tools = tools_for(row, ctx(RecordingDb()))
    await claude_sdk.ClaudeSdkProvider("m", None, "ws")._connect("s", tools)
    # D-EL: no shell built-ins
    assert seen[0].tools == claude_sdk.ALWAYS and "mcp__clark__bash" in seen[0].allowed_tools
    row["permissions"]["approval"] = []  # not listed: the SDK's own Bash
    await claude_sdk.ClaudeSdkProvider("m", None, "ws")._connect("s", tools_for(row, ctx(RecordingDb())))
    assert seen[1].tools == claude_sdk.ALWAYS + claude_sdk.SHELL and "mcp__clark__bash" not in seen[1].allowed_tools


# --- the executor (db)

POLICY = {"memory": "none", "approval": ["message_send"]}


async def setup(db, agents):
    agent = await agents(permissions=POLICY)
    other = await agents(enabled=True)
    await db.insert("agent_routes", {"from_agent": agent["id"], "to_agent": other["id"]})
    task = await open_one(Ledger(db, agent["id"]), "needs approval")
    return agent, other, task


def asks(other, results):
    async def turn(transcript, tools, events):
        results.append((await run_tool(tools, events, "p1", "message_send", {"to": other["slug"], "body": "hi"})).text)
        yield TextDelta("waiting")
        yield TurnEnd()

    return turn


async def approval_of(db, agent):
    rows = await db.select("approvals", agent_id=agent["id"])
    return rows[0] if rows else None


async def state_of(db, task):
    return (await db.select("tasks", id=task))[0]["state"]


@pytest.mark.db
async def test_listed_tool_waits_for_approval(db, agents):
    agent, other, task = await setup(db, agents)
    results = []
    chain = FakeChain(asks(other, results))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "waiting"))
    row = await approval_of(db, agent)
    assert row["state"] == "pending" and row["args"] == {"to": other["slug"], "body": "hi"}
    assert results == [approvals.APPROVAL_WAIT.format(summary=row["summary"])]
    assert await db.select("messages", to_agent=other["id"]) == []  # no message is sent
    assert len(chain.calls) == 1  # no "close the task" reminder for a waiting task


async def _is(db, task, state):
    return await state_of(db, task) == state


@pytest.mark.db
async def test_approve_runs_stored_args_once(db, agents):
    agent, other, task = await setup(db, agents)
    chain = FakeChain(asks(other, []), closes("done"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "waiting"))
        row = await approval_of(db, agent)
        assert await db.rpc("approval_decide", p_id=row["id"], p_approve=True, p_via="cli") == "approved"
        await until(lambda: _is(db, task, "done"))
    sent = await db.select("messages", to_agent=other["id"])
    assert [m["body"] for m in sent] == ["hi"]
    row = await approval_of(db, agent)
    assert row["state"] == "executed" and row["reported_at"] and row["outcome"]["output"].startswith("Sent as message")
    told = [i["content"]["text"] for i in chain.calls[1] if i["role"] == "user"]
    assert any("approved" in t and row["id"] in t for t in told)  # the agent learns the result, once
    assert await db.rpc("approval_take", p_id=row["id"], p_run=str(uuid.uuid4())) == []


@pytest.mark.db
async def test_concurrent_take_gets_one(db, agents):
    agent, _, task = await setup(db, agents)
    row = await db.insert(
        "approvals",
        {
            "agent_id": agent["id"],
            "task_id": task,
            "tool": "message_send",
            "args": {},
            "summary": "s",
            "state": "approved",
        },
    )
    run = str(uuid.uuid4())
    await Ledger(db, agent["id"]).claim_all([task], run)
    got = await asyncio.gather(*(db.rpc("approval_take", p_id=row["id"], p_run=run) for _ in range(2)))
    assert sorted(len(g) for g in got) == [0, 1]


@pytest.mark.db
async def test_deny_reported_to_agent(db, agents):
    agent, other, task = await setup(db, agents)
    chain = FakeChain(asks(other, []), closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "waiting"))
        row = await approval_of(db, agent)
        await db.rpc("approval_decide", p_id=row["id"], p_approve=False, p_via="cli")
        await until(lambda: _is(db, task, "done"))
    assert await db.select("messages", to_agent=other["id"]) == []
    assert (await approval_of(db, agent))["reported_at"]
    assert any("denied" in i["content"]["text"] for i in chain.calls[1] if i["role"] == "user")


@pytest.mark.db
async def test_estop_holds_approved(db, agents):
    agent, other, task = await setup(db, agents)
    chain = FakeChain(asks(other, []), closes("ok"))
    (state,) = await db.select("system_state", id=1)
    try:
        ex = executor(db, agent, chain)
        async with running(ex):
            await until(lambda: _is(db, task, "waiting"))
            await db.update("system_state", {"emergency_stop": True}, id=1)
            await settled(ex)
            row = await approval_of(db, agent)
            await db.rpc("approval_decide", p_id=row["id"], p_approve=True, p_via="cli")
            await settled(ex)
            assert (await approval_of(db, agent))["state"] == "approved"  # nothing executes during the stop
            assert await db.select("messages", to_agent=other["id"]) == []
            await db.update("system_state", {"emergency_stop": False}, id=1)
            await until(lambda: _is(db, task, "done"))
    finally:
        await db.update("system_state", {"emergency_stop": state["emergency_stop"]}, id=1)
    assert len(await db.select("messages", to_agent=other["id"])) == 1


@pytest.mark.db
async def test_executing_left_becomes_outcome_unknown(db, agents):
    agent, other, task = await setup(db, agents)
    row = await db.insert(
        "approvals",
        {
            "agent_id": agent["id"],
            "task_id": task,
            "tool": "message_send",
            "args": {"to": other["slug"], "body": "hi"},
            "summary": "s",
            "state": "executing",
        },
    )
    chain = FakeChain(closes("checked"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "done"))
    done = await approval_of(db, agent)
    assert done["id"] == row["id"] and done["state"] == "outcome_unknown" and done["reported_at"]
    assert await db.select("messages", to_agent=other["id"]) == []  # never run again
    assert any("outcome_unknown" in i["content"]["text"] for i in chain.calls[0] if i["role"] == "user")


@pytest.mark.db
async def test_decided_before_wait_does_not_wait_forever(db, agents):
    """F1: a decision that lands while the run is still going must not leave the task waiting."""
    agent, other, task = await setup(db, agents)

    async def decides_early(transcript, tools, events):
        await run_tool(tools, events, "p1", "message_send", {"to": other["slug"], "body": "hi"})
        row = await approval_of(db, agent)
        await db.rpc("approval_decide", p_id=row["id"], p_approve=True, p_via="cli")  # before the run ends
        yield TurnEnd()

    chain = FakeChain(decides_early, closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "done"))
    assert len(await db.select("messages", to_agent=other["id"])) == 1


@pytest.mark.db
async def test_settle_executing_marks_only_executing(db, agents):
    agent, _, task = await setup(db, agents)
    for state in ("executing", "approved"):
        await db.insert(
            "approvals",
            {"agent_id": agent["id"], "task_id": task, "tool": "t", "args": {}, "summary": "s", "state": state},
        )
    await approvals.settle_executing(db, agent["id"])
    assert sorted(r["state"] for r in await db.select("approvals", agent_id=agent["id"])) == [
        "approved",
        "outcome_unknown",
    ]


@pytest.mark.db
async def test_task_done_refused_while_approval_pending(db, agents):
    """I1: closing the task would leave the owner's decision with nothing to act on."""
    agent, other, task = await setup(db, agents)
    seen = []

    async def asks_then_closes(transcript, tools, events):
        await run_tool(tools, events, "p1", "message_send", {"to": other["slug"], "body": "hi"})
        seen.append((await run_tool(tools, events, "p2", "task_done", {"result": "asked"})).text)
        seen.append((await run_tool(tools, events, "p3", "task_failed", {"reason": "x"})).text)
        yield TurnEnd()

    async with running(executor(db, agent, FakeChain(asks_then_closes))):
        await until(lambda: _is(db, task, "waiting"))
    assert len(seen) == 2 and all("approval" in s and "not closed" in s for s in seen)
    assert (await approval_of(db, agent))["state"] == "pending"


@pytest.mark.db
async def test_approved_call_runs_through_the_tool_path(db, agents):
    """I2: the approved call is an ordinary recorded call of the run (items, ledger), not a side path."""
    agent, other, task = await setup(db, agents)
    chain = FakeChain(asks(other, []), closes("done"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "waiting"))
        row = await approval_of(db, agent)
        await db.rpc("approval_decide", p_id=row["id"], p_approve=True, p_via="cli")
        await until(lambda: _is(db, task, "done"))
    calls = await db.select("tool_calls", task_id=task, tool="message_send")
    # the request files a row; the approved call has the effect
    assert sorted(c["effect"] for c in calls) == [
        False,
        True,
    ]
    ran = next(c for c in calls if c["effect"])
    audited = [
        a
        for a in await db.select("audit_log", action="tool.call", target="message_send")
        if a["details"].get("call_id") == ran["id"]
    ]
    assert len(audited) == 1
    items = [(i["role"], i["content"].get("id")) for i in chain.calls[1]]
    assert ("tool_call", f"approval-{row['id']}") in items and ("tool_result", f"approval-{row['id']}") in items


@pytest.mark.db
async def test_failed_start_after_take_leaves_outcome_unknown(db, agents, monkeypatch):
    """I2: any exit after the take moves the row off `executing`, so the next run tells the agent."""
    agent, other, task = await setup(db, agents)
    chain = FakeChain(asks(other, []), closes("done"))
    async with running(executor(db, agent, chain)):
        await until(lambda: _is(db, task, "waiting"))
        row = await approval_of(db, agent)

        real = Ledger.begin_call

        async def lost(*a, **k):  # once: the next run, which tells the agent, may start before `settled` is seen
            monkeypatch.setattr(Ledger, "begin_call", real)
            raise LeaseLost("x")

        monkeypatch.setattr(Ledger, "begin_call", lost)
        await db.rpc("approval_decide", p_id=row["id"], p_approve=True, p_via="cli")

        async def settled():
            return (await approval_of(db, agent))["state"] == "outcome_unknown"

        await until(settled)
        await until(lambda: _is(db, task, "done"))
    assert (await approval_of(db, agent))["state"] == "outcome_unknown"
    assert any("outcome_unknown" in i["content"]["text"] for i in chain.calls[-1] if i["role"] == "user")
    assert await db.select("messages", to_agent=other["id"]) == []


async def test_an_owner_message_waits_for_the_approved_call_and_a_stop_does_not():
    """An approved call has its effect once and is never run again: the owner's next words end the run after it."""
    for stopped in (False, True):
        ex, conv, _ = _bare("t-1")
        written, going = [], asyncio.Event()
        ex.db = SimpleNamespace(update=functools.partial(_write, written), select=no_rows)

        async def handler(args, going=going):
            await going.wait()
            return ToolResult("sent")

        conv.tools = [spec()]
        conv.tools[0] = replace(conv.tools[0], direct=handler)
        row = {"id": "ap1", "task_id": "t-1", "tool": "message_send", "args": {"x": "hi"}, "summary": "s"}

        async def work(ex=ex, conv=conv, row=row):
            await approvals._execute(ex, conv, conv.work, row)
            await asyncio.sleep(5)  # what the run goes on with

        job = asyncio.create_task(work())
        await asyncio.sleep(0.01)
        ex.interrupt(job)
        await asyncio.sleep(0.01)
        assert not job.cancelling()
        if stopped:
            cancel_once(job)  # the emergency stop and the owner's Stop
        going.set()
        await asyncio.wait([job], timeout=2)
        assert job.cancelled()  # the owner's words are answered now
        assert [w["state"] for w in written] == ["outcome_unknown" if stopped else "executed"]
        ex.interrupt(later := asyncio.create_task(asyncio.sleep(5)))
        assert later.cancelling()  # nothing approved runs: at once


async def _write(written, table, values, **eq):
    written.append(values)


async def test_an_approved_call_waits_for_its_server_that_still_starts():
    """The owner's approval is used up by the take: it must not be spent on a tool whose server is not up yet."""
    ex, conv, _ = _bare("t-1")
    written, taken, beats = [], [], []
    row = {
        "id": "ap1",
        "task_id": "t-1",
        "tool": "mcp__srv__say",
        "args": {"x": "hi"},
        "summary": "s",
        "state": "approved",
    }

    async def select(table, **kw):
        return [row] if table == "approvals" else []

    async def rpc(name, **kw):
        taken.append([t.name for t in conv.tools])
        return True

    ex.db = SimpleNamespace(update=functools.partial(_write, written), select=select, rpc=rpc)
    ex.mark_progress = beats.append
    conv.tools = []
    turns = iter([True, True, False])

    async def starting(tool):
        return next(turns)

    ex.mcp = SimpleNamespace(starting=starting)

    async def handler(args):
        return ToolResult("said")

    def sync():
        if len(beats) == 2:  # the server came up during the second wait
            conv.tools = [replace(spec("mcp__srv__say"), direct=handler)]

    conv.sync_tools = sync
    conv.work.tasks = [{"id": "t-1"}]
    await approvals.run_decided(ex, conv, conv.work)
    assert taken == [["mcp__srv__say"]] and beats[:2] == [["t-1"], ["t-1"]]
    assert row["state"] == "executed"
