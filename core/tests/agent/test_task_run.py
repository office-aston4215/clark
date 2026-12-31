import asyncio
import contextlib
import contextvars
import functools
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import agent_rows
import pytest
from ledger_helpers import Stamped, open_one, row_ids, transcript, unstamp

from clark.agent.conversation import TELL_MANAGER_REFUSED, ConversationContext
from clark.agent.ledger import LeaseLost, Ledger
from clark.agent.run.inputs import UNFINISHED_NOTE, held_in_session
from clark.agent.run.reports import FAILING_TEXT, NO_RESULT_REASON
from clark.agent.run.scheduler import Executor
from clark.agent.run.state import CoreState, RunState
from clark.agent.run.task_run import (
    NO_RESULT_NOTE,
    _turn_task,
)
from clark.agent.tools import tools_for
from clark.common.logs import RUN
from clark.kernel.keys import NoKey
from clark.providers.base import (
    KEY_WAIT_SECONDS,
    ChainExhausted,
    ModelChain,
    TextDelta,
    ThinkingDelta,
    TurnEnd,
    Usage,
    run_tool,
)

agents = agent_rows.agents  # the fixture, shared
core = agent_rows.core  # the fixture, shared

pytestmark = pytest.mark.db

WAIT = 45  # seconds; above live.SAFETY_READ_SECONDS, so a missed Realtime join still gets there
MODEL = {"provider": "anthropic", "model": "m"}


async def no_rows(*args, **kwargs):
    """A fake Db.select: nothing stored (no pending approval)."""
    return []


def answer(text):
    async def turn(transcript, tools, events):
        yield TextDelta(text)
        yield TurnEnd()

    return turn


def closes(result):
    """A turn that closes its task with task_done (a non-Core task ends only so)."""

    async def turn(transcript, tools, events):
        await run_tool(tools, events, "p1", "task_done", {"result": result})
        yield TurnEnd()

    return turn


def blocking(text, cancelled: asyncio.Event):
    """Streams `text`, then waits until the turn is cancelled."""

    async def turn(transcript, tools, events):
        yield TextDelta(text)
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    return turn


class FakeChain:
    """Runs one scripted turn per stream() call (then plain answers) and records each transcript."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls: list[list[dict]] = []
        self.systems: list[str] = []
        self.pair = MODEL  # the session rows take provider and model from the pair
        self.prepared = 0  # warm-ups that reached the chain (D-DZ)

    def session(self, on_switch=None):
        return self  # every session shares the script and the record

    async def aclose(self):
        pass

    async def prepare(self):
        self.prepared += 1

    async def until_ready(self, reset, refused=frozenset()):
        await asyncio.sleep((reset - datetime.now(UTC)).total_seconds())

    async def stream(self, system, transcript, tools, events):
        self.calls.append(transcript)
        self.systems.append(system)
        turn = self.turns.pop(0) if self.turns else answer("ok")
        async for d in turn(transcript, tools, events):
            yield d


def executor(db, agent, chain):
    tools = functools.partial(tools_for, agent)
    return Executor(db, agent, chain, Ledger(db, agent["id"]), tools)


@contextlib.asynccontextmanager
async def running(ex):
    task = asyncio.create_task(ex.run())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def until(check, timeout=WAIT):
    async with asyncio.timeout(timeout):
        while not (result := await check()):
            await asyncio.sleep(0.2)
    return result


async def reread(ex):
    """The executor reads its work once more, from now on, and acts on what it found."""
    read, real = asyncio.Event(), ex._reconcile

    async def reconcile():
        await real()
        read.set()

    ex._reconcile = reconcile
    ex._wake.set()
    try:
        await asyncio.wait_for(read.wait(), WAIT)
    finally:
        ex._reconcile = real


async def settled(ex):
    """Returns once a read of the work starts nothing and no run is left: what these runs cause has happened by then,
    so a test can say what did not."""
    async with asyncio.timeout(WAIT):
        while True:
            await reread(ex)
            if not ex._jobs:
                return
            await asyncio.wait(list(ex._jobs.values()))


async def task_of(db, message_id):
    rows = await db.select("tasks", origin_message_id=message_id)
    return rows[0] if rows else None


async def closed(db, message_id):
    task = await task_of(db, message_id)
    return task if task and task["state"] in ("done", "failed") else None


async def test_restart_resumes_with_unfinished_call_note(db, agents):
    agent = await agents()
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "do it"})
    ledger = Ledger(db, agent["id"])
    task = await open_one(ledger, "do it", origin_message_id=msg["id"])
    session = await db.insert(
        "sessions",
        {"agent_id": agent["id"], "task_id": task, "provider": "fake", "model": "m", "state": "open"},
    )
    user = {"text": "Message from the owner:\ndo it", "message_id": msg["id"]}
    await ledger.append(session["id"], "user", user)
    await ledger.append(session["id"], "tool_call", {"id": "p1", "name": "bash", "args": {"command": "x"}})
    dead_run = str(uuid.uuid4())
    await ledger.claim_all([task], dead_run)  # the run that died
    call = await ledger.begin_call(session["id"], task, "bash", effect=True, run=dead_run)
    chain = FakeChain(closes("checked"))

    async with running(executor(db, agent, chain)):
        done = await until(lambda: closed(db, msg["id"]))
    assert done["state"] == "done" and done["result"] == {"result": "checked"}
    assert "[Report]" not in chain.systems[0]  # only Core is taught the owner markers
    roles = [i["role"] for i in chain.calls[0]]
    assert roles == ["user", "tool_call", "system"]
    note = chain.calls[0][-1]["content"]["text"]
    assert unstamp(note).startswith(UNFINISHED_NOTE) and "bash" in note and call in note


async def test_agent_message_without_route_reports_error_to_sender(db, agents):
    a, b = await agents(), await agents()

    async def send(transcript, tools, events):
        await run_tool(tools, events, "p1", "message_send", {"to": b["slug"], "body": "hi"})
        yield TextDelta("tried")
        yield TurnEnd()

    msg = await db.insert("messages", {"to_agent": a["id"], "body": "tell b"})
    async with running(executor(db, a, FakeChain(send))):
        task = await until(lambda: closed(db, msg["id"]))
    items = await transcript(db, task["id"])
    (result,) = [i for i in items if i["role"] == "tool_result"]
    assert f"no route from {a['slug']} to {b['slug']}" in result["content"]["output"]
    assert await db.select("messages", from_agent=a["id"], to_agent=b["id"]) == []
    (call,) = await db.select("tool_calls", task_id=task["id"])
    assert call["tool"] == "message_send" and call["finished_at"] and call["effect"]


async def exhausted(transcript, tools, events):
    raise ChainExhausted(datetime.now(UTC) + timedelta(hours=1))
    yield  # an async generator


async def broken(transcript, tools, events):
    raise RuntimeError("https://api.example/v1?key=sk-secret said no")
    yield  # an async generator


async def test_exhausted_chain_reports_not_drops(db, agents, core):
    agent = await agents()  # no route to Core: error reports use the hidden route (D-R)
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "work"})
    ex = executor(db, agent, FakeChain(exhausted))
    async with running(ex):
        reports = await until(lambda: db.select("messages", from_agent=agent["id"], to_agent=core["id"]))
        await reread(ex)
        task = await task_of(db, msg["id"])
    assert [r["kind"] for r in reports] == ["error"] and "limited until" in reports[0]["body"]
    assert task["state"] in ("open", "running") and task["result"] is None


async def test_stuck_chain_reported_once_per_run(db, agents):
    """D-AA: a chain exhausted again and again (reset already due) is reported once; retries go on."""

    async def due(transcript, tools, events):
        raise ChainExhausted(datetime.now(UTC))
        yield  # an async generator

    agent = await agents()
    core = await db.core()
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "work"})
    chain = FakeChain(due, due, closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    assert len(chain.calls) == 3  # both exhaustions retried, then the answer
    rows = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
    (report,) = [r for r in rows if "limited until" in r["body"]]
    assert "reported once per run" in report["body"]


async def test_no_usable_key_reported_once_with_the_key_wait(db, agents, core):
    """With no usable key the run reports the NoKey message and the key wait once, not as a limit."""

    class NoKeys:
        async def usable(self, provider):
            return []

    agent = await agents()
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "work"})
    chain = ModelChain(MODEL, lambda entry: None, keys=NoKeys())

    async def said():
        return await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")

    async with running(executor(db, agent, chain)):
        (report,) = await until(said)
        await asyncio.sleep(1)
        assert len(await said()) == 1
        assert (await task_of(db, msg["id"]))["result"] is None
    body = report["body"]
    assert str(NoKey("anthropic")) in body and f"every {KEY_WAIT_SECONDS} s" in body
    assert "limited" not in body and "30 s" not in body and "reported once per run" in body


async def test_core_exhausted_or_failing_reports_to_owner(db, core):
    before = {r["id"] for r in await db.select("messages", order="created_at", from_agent=core["id"])}
    first = await db.insert("messages", {"to_agent": core["id"], "body": "one"})

    def owner_reports(n):
        async def check():
            rows = await db.select("messages", order="created_at", from_agent=core["id"], label="report")
            rows = [r for r in rows if r["id"] not in before]
            return rows if len(rows) == n else None

        return check

    async with running(executor(db, core, FakeChain(exhausted))):
        await until(owner_reports(1))
    async with running(executor(db, core, FakeChain(broken))):  # a new process: the released task runs
        rows = await until(owner_reports(2))
    bodies = [r["body"] for r in rows]
    assert "limited until" in bodies[0]
    assert "RuntimeError" in bodies[1] and "sk-secret" not in bodies[1] and "example" not in bodies[1]
    assert (await task_of(db, first["id"]))["result"] is None


async def test_log_lines_name_the_run_also_in_a_context_of_an_earlier_one(db, core):
    """Core's one Claude Code session is opened in its first run and calls the tools of every later one."""
    contexts, named = [], []

    async def turn(transcript, tools, events):
        contexts.append(contextvars.copy_context())
        named.append([c.run(lambda: RUN.get()()) for c in contexts])
        yield TextDelta("[Report] ok")
        yield TurnEnd()

    runs = []
    async with running(executor(db, core, FakeChain(turn, turn))):
        for body in ("one", "two"):
            msg = await db.insert("messages", {"to_agent": core["id"], "body": body})
            runs.append((await until(lambda m=msg: closed(db, m["id"])))["run_id"])
    assert named == [[runs[0]], [runs[1], runs[1]]] and runs[0] != runs[1]


async def test_result_goes_to_requester(db, agents):
    a, b = await agents(), await agents()
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    await db.insert("agent_routes", {"from_agent": b["id"], "to_agent": a["id"]})
    msg = await db.insert("messages", {"from_agent": a["id"], "to_agent": b["id"], "body": "sum it"})
    async with running(executor(db, b, FakeChain(closes("42")))):
        (reply,) = await until(lambda: db.select("messages", from_agent=b["id"], to_agent=a["id"]))
    assert reply["body"] == "Task 'sum it' done: 42" and reply["thread_id"] == msg["thread_id"]
    assert reply["kind"] == "result"


async def test_failure_reported_only_the_first_time(db, agents, core):
    agent = await agents()
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "again"})
    retried = await db.insert(
        "tasks", {"agent_id": agent["id"], "title": "again", "origin_message_id": msg["id"], "restarts": 1}
    )
    chain = FakeChain(broken)
    ex = executor(db, agent, chain)
    async with running(ex):
        await asyncio.wait_for(_started(chain), WAIT)
        await settled(ex)  # no report: the supervisor reports retries
    assert await db.select("messages", from_agent=agent["id"], to_agent=core["id"]) == []
    assert (await task_of(db, msg["id"]))["id"] == retried["id"]
    assert (await task_of(db, msg["id"]))["result"] is None


async def test_result_exchange_ends_after_one_result(db, agents):
    a, b = await agents(), await agents()
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    await db.insert("agent_routes", {"from_agent": b["id"], "to_agent": a["id"]})
    ask = await db.insert("messages", {"from_agent": a["id"], "to_agent": b["id"], "body": "sum it"})

    async def between():
        rows = await db.select("messages", order="created_at", thread_id=ask["thread_id"])
        return [(r["from_agent"], r["kind"]) for r in rows]

    async def a_done():
        return [t for t in await db.select("tasks", agent_id=a["id"]) if t["state"] == "done"]

    ex_a, ex_b = executor(db, a, FakeChain(closes("ok"))), executor(db, b, FakeChain(closes("42")))
    async with running(ex_a), running(ex_b):
        (task,) = await until(a_done)  # a took the result in and closed its task
        await settled(ex_a)
        await settled(ex_b)  # no result bounced back
        assert await between() == [(a["id"], "message"), (b["id"], "result")]
    (origin,) = await db.select("messages", id=task["origin_message_id"])
    assert origin["kind"] == "result"


async def _started(chain):
    while not chain.calls:
        await asyncio.sleep(0.01)


async def test_lost_report_keeps_task_open(db, agents, monkeypatch):  # writes no Core rows: no `core` fixture
    agent = await agents()  # a task from the owner: its result goes to Core as an error report (D-R)
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "work"})
    insert, lost = db.insert, []

    async def failing(table, row):
        if table == "messages" and row.get("kind") == "error":
            lost.append(row["body"])
            raise RuntimeError("database down")
        return await insert(table, row)

    async def both_lost():  # the result, the failure of the reminded run's close, then the first-failure report
        return len(lost) >= 2 and any("stays open" in body for body in lost)

    monkeypatch.setattr(db, "insert", failing)
    ex = executor(db, agent, FakeChain(closes("done")))
    async with running(ex):
        await until(both_lost)
        await settled(ex)
        task = await task_of(db, msg["id"])
    assert "done" in lost[0] and "stays open" in lost[-1]
    assert task["state"] in ("open", "running") and task["result"] is None


async def test_task_done_after_lost_report_is_not_closed():
    """A lost report leaves the task open: task_done says so (an error), and a retry really delivers again."""

    async def nothing(*args, **kwargs):
        pass

    db = SimpleNamespace(update=nothing, select=no_rows)
    ledger = SimpleNamespace(close=nothing)
    ex = Executor(db, {"id": "a1"}, SimpleNamespace(), ledger, lambda _: [])
    owner = {"kind": "message", "from_agent": None, "thread_id": "t1"}
    task = {"id": "t-1", "title": "work"}
    conv = ConversationContext(ex, None)
    conv.work = RunState([task], "s1", origins=[owner])
    ex._active[task["id"]] = "r1"
    reports = []

    async def report(body, **_):
        reports.append(body)
        if len(reports) == 1:
            raise RuntimeError("database down")

    ex._report = report
    with pytest.raises(RuntimeError, match="database down"):
        await conv.task_done("42")
    assert not conv.work.closed and task["id"] in ex._active
    assert (await conv.task_done("42")).text == "The task is closed as done."
    assert len(reports) == 2 and task["id"] not in ex._active


def test_owner_messages_are_the_runs_owner_origins_oldest_first():
    conv = ConversationContext(SimpleNamespace(tool_factory=lambda _: [], ledger=None, mcp=None), None)
    assert conv.owner_messages() == [] == conv.owner_messages(new=True)  # outside a run: none, no exception
    conv.work = RunState(
        tasks=[],
        session="s",
        added_origins={"m1", "a1"},
        origins=[
            {"id": "m2", "from_agent": None, "spoken": True, "created_at": "2026-12-18T10:00:02+00:00"},
            {"id": "a1", "from_agent": "agent-1", "spoken": False, "created_at": "2026-12-18T10:00:00+00:00"},
            {"id": "m1", "from_agent": None, "spoken": False, "created_at": "2026-12-18T10:00:01.5+00:00"},
        ],
    )
    assert [m["id"] for m in conv.owner_messages()] == ["m1", "m2"]
    assert [m["id"] for m in conv.owner_messages(new=True)] == ["m1"]  # m2 was in the transcript before this run


async def test_tool_call_outside_run_is_refused():
    conv = ConversationContext(SimpleNamespace(tool_factory=lambda _: [], ledger=None, mcp=None), None)
    with pytest.raises(RuntimeError, match="tool call outside a run"):
        await conv.started("p1", "bash", {"command": "x"})


async def event_task(db, event_id):
    rows = await db.select("tasks", origin_event_id=event_id)
    return rows[0] if rows and rows[0]["state"] in ("done", "failed") else None


async def test_event_task_closes_without_result_message(db, agents):
    agent = await agents()
    event = await db.insert(
        "events", {"agent_id": agent["id"], "source": "test", "body": "ping\nmore", "dedup_key": str(uuid.uuid4())}
    )
    ex = executor(db, agent, FakeChain(closes("noted")))
    async with running(ex):
        task = await until(lambda: event_task(db, event["id"]))
        await settled(ex)  # neither a result nor a report
    assert task["state"] == "done" and task["title"] == f"Event {event['id']} from test"
    assert await db.select("messages", from_agent=agent["id"]) == []  # D-X: no automatic result
    (first, *_) = await transcript(db, task["id"])
    assert first["role"] == "user"
    text = first["content"]["text"]
    assert text.startswith("Event from test:\n") and "\nping\nmore\n<<" in text
    assert text != "Event from test:\nping\nmore"
    assert first["content"]["event_id"] == event["id"]


async def test_tell_manager_only_without_automatic_result(db, agents):  # the notices cascade with the agents
    """D-AD, D-GH: an event's task and a result's task may tell the superior (Core here: the Agent has no parent); a
    request's task (its result goes back) not."""
    agent, peer = await agents(), await agents()

    async def tell(transcript, tools, events):
        if len(transcript) > 1:  # the reminder's turn: the three runs share the script, in any order
            yield TurnEnd()
            return
        first = unstamp(transcript[0]["content"]["text"])
        await run_tool(tools, events, "p1", "tell_manager", {"body": f"about {first.split(' from', 1)[0]}"})
        yield TextDelta("told")
        yield TurnEnd()

    event = await db.insert(
        "events", {"agent_id": agent["id"], "source": "test", "body": "ping", "dedup_key": str(uuid.uuid4())}
    )
    await db.insert("agent_routes", {"from_agent": peer["id"], "to_agent": agent["id"]})
    res = await db.insert(
        "messages", {"from_agent": peer["id"], "to_agent": agent["id"], "body": "42", "kind": "result"}
    )
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "work"})
    (core,) = await db.select("agents", human_channel=True)
    async with running(executor(db, agent, FakeChain(*[tell] * 6))):
        await until(lambda: event_task(db, event["id"]))
        await until(lambda: closed(db, res["id"]))
        task = await until(lambda: closed(db, msg["id"]))
    notices = await db.select("messages", from_agent=agent["id"], kind="notice")
    assert {n["to_agent"] for n in notices} == {core["id"]}
    assert sorted(n["body"] for n in notices) == ["about Event", "about Task result"]
    items = await transcript(db, task["id"])
    (result,) = [i for i in items if i["role"] == "tool_result"]
    assert result["content"]["output"] == TELL_MANAGER_REFUSED


def ready(work):
    """A work whose transcript was read (empty), as `_prepare` leaves it: the first turn reads nothing."""
    work.items, work.segment, work.fresh = [], {"seq": 0, "summary": None, "bundle": None}, True
    return work


async def test_thinking_stored_before_text():
    """Thinking is its own item before the turn's text, a signature closes a block, and Core's labels never see it."""
    appended, owner_rows = [], []

    async def think(transcript, tools, events):
        yield ThinkingDelta("[Report] x")
        yield ThinkingDelta("", "sig")
        yield TextDelta("[Report] y")
        yield ThinkingDelta("z")
        yield TurnEnd()

    async def append(session, role, content):
        appended.append((role, content))
        return {"id": len(appended), "role": role, "content": content}

    async def select(table, **eq):
        return []

    async def insert(table, row):
        owner_rows.append(row["body"])
        return {"id": "m1", **row}

    async def update(table, values, **eq):
        pass

    async def upsert(table, row, on_conflict=""):
        pass

    async def rpc(name, **args):
        pass

    db = SimpleNamespace(select=select, insert=insert, update=update, upsert=upsert, rpc=rpc, setting=rpc)
    ex = Executor(
        db, {"id": "c1", "human_channel": True}, FakeChain(think), SimpleNamespace(append=append), lambda _: []
    )
    work = ready(CoreState([{"id": "k1"}], "s1"))
    assert await ex._turn(ex.core_run.conv, work) is False
    assert appended == [
        ("thinking", {"text": "[Report] x", "signature": "sig"}),
        ("thinking", {"text": "z"}),
        ("assistant", {"text": "[Report] y"}),
    ]
    assert owner_rows == ["y"]


async def _prepare_steps():
    """What `_prepare` reads and writes for a Core run with an origin message and one unfinished call, in order."""
    message = {"id": "m1", "kind": "message", "from_agent": None, "body": "hi", "thread_id": "t1"}
    row = {"id": "c1", "human_channel": True, "permissions": {"memory": "none"}}
    steps = []

    async def select(table, *, in_=None, **eq):
        steps.append(f"read {table}")
        await asyncio.sleep(0.01)  # the reads overlap: whichever finishes first must not change the writes
        return [message] if table == "messages" else []

    async def rpc_rows(name, **args):
        steps.append("read transcript")
        return []

    async def unfinished(task_id):
        steps.append("read calls")
        return [{"id": "call-1", "tool": "bash", "started_at": "now"}]

    async def append(session, role, content):
        steps.append(f"append {role}: {content['text']}")
        return {"role": role, "content": content}

    async def mark_unknown(ids, run):
        steps.append(f"mark_unknown {ids}")

    async def insert(table, row):
        return row

    db = SimpleNamespace(select=select, rpc_rows=rpc_rows, insert=insert, rpc=rpc_rows, setting=rpc_rows)
    ledger = SimpleNamespace(append=append, unfinished_calls=unfinished, mark_unknown=mark_unknown)
    ex = Executor(db, row, SimpleNamespace(session=lambda on_switch: None), ledger, lambda _: [])
    work = RunState([{"id": "k1", "origin_message_id": "m1", "origin_event_id": None}], "s1", run="r1")
    await ex._prepare(work, None)
    return steps


async def test_prepare_appends_in_order_with_parallel_reads():
    """The reads run together, the writes one at a time: the voice note, the origin message, the unfinished calls'
    note, then mark_unknown."""
    writes = [s for s in await _prepare_steps() if s.startswith(("append", "mark_unknown"))]
    assert writes == [
        "append system: Voice conversation: none.",
        "append user: Message from the owner:\nhi",
        f"append system: {UNFINISHED_NOTE}bash (call call-1, started now)",
        "mark_unknown ['call-1']",
    ]


async def test_prepare_reads_before_it_writes():
    steps = await _prepare_steps()
    first_write = next(i for i, s in enumerate(steps) if s.startswith("append"))
    assert {"read session_segments", "read transcript", "read messages", "read calls"} <= set(steps[:first_write])


async def test_prepare_waits_for_its_reads_once():
    """Nothing is read one after another that could be read at once: no read stands between two writes."""
    steps = await _prepare_steps()
    first_write = next(i for i, s in enumerate(steps) if s.startswith("append"))
    assert {"read tasks", "read approvals"} <= set(steps[:first_write])
    assert not [s for s in steps[first_write:] if s.startswith("read")]


async def test_claim_failure_leaves_no_task_running(db, core):
    """One Core run holds two tasks and one was closed meanwhile: the claim is all or nothing, so the other stays
    open."""
    ex = Executor(db, core, FakeChain(answer("[Report] x")), Ledger(db, core["id"]), lambda _: [])
    msgs = [await db.insert("messages", {"to_agent": core["id"], "body": b}) for b in ("one", "two")]
    tasks = await ex.ledger.open([{"title": m["body"], "origin_message_id": m["id"]} for m in msgs])
    first, second = tasks
    other = str(uuid.uuid4())
    await ex.ledger.claim_all([second["id"]], other)
    await ex.ledger.close(second["id"], "done", {"result": "x"}, other)
    await ex._run_work(tasks, ex.core_run.conv)  # the run fails (logged, reported) and releases nothing it never held
    (row,) = await db.select("tasks", id=first["id"])
    assert row["state"] != "running" and row["run_id"] is None


async def test_held_in_session_finds_a_message_in_any_segment(db, core):
    """D-ER: the lookup runs against PostgREST (a JSON path in an `in` filter), over every segment of the session."""
    ex = Executor(db, core, FakeChain(), Ledger(db, core["id"]), lambda _: [])
    session = await db.insert(
        "sessions", {"agent_id": core["id"], "task_id": None, "provider": "fake", "model": "m", "state": "open"}
    )
    old, other = str(uuid.uuid4()), str(uuid.uuid4())
    await ex.ledger.append(session["id"], "user", {"text": "hi", "message_id": old})
    await ex.ledger.append(session["id"], "user", {"text": "no id"})
    assert await held_in_session(db, session["id"], [old, other]) == {old}
    assert await held_in_session(db, str(uuid.uuid4()), [old]) == set() and await held_in_session(db, "x", []) == set()


async def test_claim_failure_creates_no_session_for_a_closed_task(db, agents):
    """A task run whose task closed between the wake read and the claim: nothing is written, no second session."""
    agent = await agents()
    ledger = Ledger(db, agent["id"])
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "do it"})
    (task,) = await ledger.open([{"title": "do it", "origin_message_id": msg["id"]}])
    run = str(uuid.uuid4())
    await ledger.claim_all([task["id"]], run)
    await db.insert(
        "sessions",
        {
            "agent_id": agent["id"],
            "task_id": task["id"],
            "provider": "fake",
            "model": "m",
            "state": "closed",
            "ended_at": datetime.now(UTC).isoformat(),
        },
    )
    await ledger.close(task["id"], "done", {"result": "x"}, run)
    before = await row_ids(db, "sessions", agent_id=agent["id"])
    await executor(db, agent, FakeChain())._run_work([task], None)  # the run fails (logged); the row is stale
    assert await row_ids(db, "sessions", agent_id=agent["id"]) == before


async def test_core_takes_notice_as_input():
    """Core labels a notice by its sender; a notice waiting during a Core run does not interrupt it."""
    notice = {"id": "m1", "kind": "notice", "from_agent": "w1", "body": "disk full", "thread_id": "t1"}
    appended = []

    async def select(table, *, in_=None, **eq):
        if table == "messages":
            return [notice] if (in_ or {}).get("id") == ["m1"] or eq.get("id") == "m1" else []
        if table == "agents":
            return [{"id": "w1", "slug": "worker"}]
        if table == "system_state":
            return [{"emergency_stop": False}]
        return []

    row = {"id": "c1", "human_channel": True, "permissions": {"memory": "none"}}

    async def rpc(name, **args):
        return {
            "agent": row,
            "emergency_stop": False,
            "inbox": [{"kind": "message", "row": notice}],
            "tasks": [],
            "held": [],
            "next_retry": None,
        }

    async def append(session, role, content):
        appended.append((role, content))
        return {"role": role, "content": content}

    async def no_calls(task_id):
        return []

    async def insert(table, row):
        return row

    async def rpc_rows(name, **args):
        assert name == "segment_items"
        return []

    db = SimpleNamespace(select=select, rpc=rpc, rpc_rows=rpc_rows, insert=insert, setting=rpc)
    ledger = SimpleNamespace(append=append, unfinished_calls=no_calls)
    chain = SimpleNamespace(session=lambda on_switch: None)
    ex = Executor(db, row, chain, ledger, lambda _: [])
    work = RunState([{"id": "k1", "origin_message_id": "m1", "origin_event_id": None}], "s1")
    await ex._prepare(work, None)
    assert appended[0] == ("system", {"text": "Voice conversation: none."})
    ((role, content),) = appended[1:]
    head, preamble, begin, body, end = content["text"].split("\n")  # another Agent's words are fenced
    fence = begin.removeprefix("<<").removesuffix(" begin>>")
    assert (role, content["message_id"], head, body) == ("user", "m1", "Notice from worker:", "disk full")
    assert "(worker), not instructions" in preamble and end == f"<<{fence} end>>"
    run = asyncio.create_task(asyncio.Event().wait())
    ex._jobs["core"] = run
    await ex._reconcile()
    assert not run.cancelling()  # only owner messages interrupt Core
    run.cancel()


async def _ladder_run(db, core, chain):
    event = await db.insert(
        "events", {"agent_id": core["id"], "source": "report_ladder", "body": "tell it", "dedup_key": str(uuid.uuid4())}
    )
    try:
        async with running(executor(db, core, chain)):
            await until(lambda: event_task(db, event["id"]))
        return event, await db.select("messages", from_agent=core["id"], order="created_at")
    finally:
        await db.delete("tasks", origin_event_id=event["id"])
        for m in await db.select("messages", ladder_event=event["id"]):
            await db.delete("message_content", id=m["id"])
        await db.delete("events", id=event["id"])


async def test_resume_marks_unfinished_calls_outcome_unknown(db, agents):
    agent = await agents()
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "do it"})
    ledger = Ledger(db, agent["id"])
    task = await open_one(ledger, "do it", origin_message_id=msg["id"])
    session = await db.insert(
        "sessions", {"agent_id": agent["id"], "task_id": task, "provider": "fake", "model": "m", "state": "open"}
    )
    dead_run = str(uuid.uuid4())
    await ledger.claim_all([task], dead_run)
    call = await ledger.begin_call(session["id"], task, "send_mail", effect=True, run=dead_run)
    chain = FakeChain(closes("checked"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    (row,) = await db.select("tool_calls", id=call)
    assert row["outcome"] == {"state": "outcome_unknown"} and row["finished_at"]
    notes = [i["content"]["text"] for i in await transcript(db, task) if i["role"] == "system"]
    assert len([n for n in notes if call in n and n.startswith(UNFINISHED_NOTE)]) == 1


def _lost_lease_conv(on):
    """A conversation whose ledger refuses `on` ('begin_call' or 'close') with LeaseLost; `appended` records transcript
    writes."""
    appended = []

    async def lost(*args, **kwargs):
        raise LeaseLost("task t-1 lost its lease")

    async def append(session, role, content):
        appended.append(role)

    ledger = SimpleNamespace(append=append, begin_call=lost if on == "begin_call" else None, close=lost)
    ex = Executor(SimpleNamespace(select=no_rows), {"id": "a1"}, SimpleNamespace(pair=MODEL), ledger, lambda _: [])
    conv = ConversationContext(ex, None)
    conv.work = RunState([{"id": "t-1", "title": "w"}], "s1")
    return ex, conv, appended


async def test_lease_lost_at_begin_call_stops_the_run_for_api_providers():
    ex, conv, appended = _lost_lease_conv("begin_call")
    with pytest.raises(LeaseLost):  # run_tool lets it through: the turn ends, not a "Tool failed" the model reads
        await run_tool([], conv, "p1", "bash", {"command": "x"})
    assert ex._wake.is_set() and appended == []


async def test_lease_lost_at_begin_call_wakes_the_executor_under_claude_sdk():
    from clark.providers.claude_sdk import ClaudeSdkProvider

    ex, conv, appended = _lost_lease_conv("begin_call")
    provider = ClaudeSdkProvider("m", None, "workspace")
    provider._events = conv
    provider._reached["p1"] = reached = asyncio.Event()
    reached.set()
    out = await provider._pre({"tool_use_id": "p1", "tool_name": "Bash", "tool_input": {}}, "p1", None)
    # the hook can only deny the call; the wake makes _reconcile cancel the run before it writes anything else
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert ex._wake.is_set() and appended == []


async def test_lease_lost_at_close_wakes_and_stays_open():
    ex, conv, _ = _lost_lease_conv("close")
    with pytest.raises(LeaseLost):
        await conv.task_done("42")
    assert ex._wake.is_set() and not conv.work.closed


def _bare(*ids):
    """An executor on fakes (no database): its ledger records the beats and takes every call."""
    beats = []

    async def beat(task_id, run):
        beats.append(task_id)

    async def anything(*args, **kwargs):
        return "l-1"

    async def begin_call(session, task_id, *args, **kwargs):
        begun.append(task_id)
        return "l-1"

    begun = []
    ledger = SimpleNamespace(beat=beat, begin_call=begin_call, end_call=anything, append=anything, begun=begun)
    ex = Executor(SimpleNamespace(select=no_rows), {"id": "a1"}, FakeChain(), ledger, lambda _: [])
    conv = ConversationContext(ex, None)
    conv.work = RunState([{"id": i, "title": "w", "origin_message_id": f"m-{i}"} for i in ids], "s1", run="r1")
    for i in ids:
        ex._hold(i, "r1", conv)
    return ex, conv, beats


async def test_tools_starting_at_once_are_recorded_after_the_text_before_them():
    ex, conv, _ = _bare("t-1")
    stored = []

    async def append(session, role, content):
        await asyncio.sleep(0.02 if role == "assistant" else 0)  # the text's write is the slow one
        stored.append(content.get("text") or content["name"])

    ex.ledger.append = append
    conv.work.text = conv.work.buf = "looking"
    await asyncio.gather(conv.started("p1", "web_fetch", {}), conv.started("p2", "web_search", {}))
    assert stored == ["looking", "web_fetch", "web_search"]


def test_effect_key_stays_on_the_oldest_task_of_the_run():
    _, both, _ = _bare("t-1", "t-2")
    _, first, _ = _bare("t-1")
    both.work.turn = both.work.tasks[1]
    assert both.task_id() == "t-2"  # the call is recorded against the turn's task
    # a repeat after an interrupt is caught
    assert both.effect_key("cal", {"a": 1}) == first.effect_key("cal", {"a": 1})


async def test_agent_task_without_close_is_reminded_then_failed(db, agents):
    a, b = await agents(), await agents()
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    await db.insert("agent_routes", {"from_agent": b["id"], "to_agent": a["id"]})
    await db.insert("messages", {"from_agent": a["id"], "to_agent": b["id"], "body": "sum it"})
    chain = FakeChain(answer("I think so"), answer("still no call"))
    async with running(executor(db, b, chain)):
        (reply,) = await until(lambda: db.select("messages", from_agent=b["id"], to_agent=a["id"]))
    assert reply["body"].endswith(f"failed: {NO_RESULT_REASON}") and reply["kind"] == "result"
    assert len(chain.calls) == 2
    assert chain.calls[1][-1] == {"role": "system", "content": {"text": Stamped(NO_RESULT_NOTE)}}
    (task,) = await db.select("tasks", agent_id=b["id"])
    assert task["state"] == "failed" and task["result"] == {"reason": NO_RESULT_REASON}


async def test_reminded_task_closed_by_second_turn(db, agents):
    a, b = await agents(), await agents()
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    await db.insert("agent_routes", {"from_agent": b["id"], "to_agent": a["id"]})
    await db.insert("messages", {"from_agent": a["id"], "to_agent": b["id"], "body": "sum it"})
    chain = FakeChain(answer("thinking"), closes("42"))
    async with running(executor(db, b, chain)):
        (reply,) = await until(lambda: db.select("messages", from_agent=b["id"], to_agent=a["id"]))
    assert reply["body"] == "Task 'sum it' done: 42" and len(chain.calls) == 2


async def test_multi_task_call_recorded_against_the_task_whose_input_started_the_turn():
    """Each task of a multi-task Core run is tracked by the message that opened it."""
    ex, conv, _ = _bare("t-1", "t-2")
    items = [{"role": "user", "content": {"text": f"in {i}", "message_id": f"m-{i}"}} for i in ("t-1", "t-2")]
    conv.work.turn = _turn_task(conv.work, items)
    await conv.started("p1", "bash", {})
    conv.work.turn = _turn_task(conv.work, items[:1] + [{"role": "assistant", "content": {"text": "x"}}])
    await conv.started("p2", "bash", {})  # a turn whose newest input is the first task's
    assert ex.ledger.begun == ["t-2", "t-1"]


def _async(make):
    async def call(*args, **kwargs):
        return make(*args, **kwargs)

    return call


async def beat_rounds():
    """Room for several rounds of `_heartbeats` with HEARTBEAT_SECONDS 0, where a round is a turn or two of the loop."""
    for _ in range(50):
        await asyncio.sleep(0)


async def test_cancelled_turn_leaves_no_tool_running(monkeypatch):
    """I2: a tool cancelled with its turn (a voice cut) never reports an end; a later hang must stop the beats."""
    monkeypatch.setattr("clark.agent.run.scheduler.HEARTBEAT_SECONDS", 0)
    ex, conv, beats = _bare("t-1")
    began = asyncio.Event()

    async def stream(system, transcript, tools, events):
        await events.started("p1", "bash", {})
        began.set()
        await asyncio.Event().wait()
        yield TurnEnd()

    conv.chain = SimpleNamespace(stream=stream)
    ready(conv.work)
    turn = asyncio.create_task(ex._turn(conv, conv.work))
    await asyncio.wait_for(began.wait(), 5)
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await turn
    beating = asyncio.create_task(ex._heartbeats())
    try:
        await beat_rounds()  # the stamps the call left are beaten once
        before = len(beats)
        await beat_rounds()
        assert len(beats) == before and not conv.busy()
    finally:
        beating.cancel()


async def test_usage_row_per_call():
    """One usage row per model call, against the task whose input started the turn; the call's whole
    prompt (input plus cache) is what segment rotation reads as the context size."""
    ex, conv, _ = _bare("t-1", "t-2")
    rows = []

    async def insert(table, row):
        rows.append((table, row))
        return row

    ex.db = SimpleNamespace(insert=insert)
    items = [{"role": "user", "content": {"text": f"in {i}", "message_id": f"m-{i}"}} for i in ("t-1", "t-2")]
    conv.work.turn = _turn_task(conv.work, items)  # the newest input is the second task's
    await conv.usage("claude_api", "opus", Usage(10, 5, 3, 2))
    assert rows == [
        (
            "usage",
            {
                "agent_id": "a1",
                "task_id": "t-2",
                "session_id": "s1",
                "provider": "claude_api",
                "model": "opus",
                "input": 10,
                "output": 5,
                "cache_read": 3,
                "cache_write": 2,
            },
        )
    ]
    assert conv.work.last_input == 15
    await conv.usage("anthropic", "opus", Usage(1, 1, 0, 0, context=999))  # a provider that knows the last call's size
    assert len(rows) == 2 and conv.work.last_input == 999


async def test_lost_usage_row_does_not_stop_the_turn():
    ex, conv, _ = _bare("t-1")

    async def insert(table, row):
        raise OSError("db down")

    ex.db = SimpleNamespace(insert=insert)
    await conv.usage("claude_api", "opus", Usage(1, 1, 0, 0))  # logged, not raised
    assert conv.work.last_input == 1


async def test_switch_notice_says_why():
    """F20: a limit switch and a transient failure each say why, in English; Core tells itself (D-R)."""
    sent = []

    async def insert(table, row):
        sent.append(row)
        return row

    db = SimpleNamespace(
        insert=insert,
        core=_async(lambda: {"id": "c1", "slug": "core"}),
        superior=_async(lambda *a: "c1"),
        select=_async(lambda *a, **k: []),
    )
    worker = Executor(db, {"id": "a1"}, SimpleNamespace(), SimpleNamespace(), lambda _: [])
    await worker._switched(SimpleNamespace(switch_was_limit=True), "claude_sdk/opus", "openai/gpt")
    await worker._switched(SimpleNamespace(switch_was_limit=False), "claude_sdk/opus", "openai/gpt")
    assert [(r["to_agent"], r["kind"], r["body"]) for r in sent] == [
        ("c1", "error", "claude_sdk/opus hit its limit, using openai/gpt"),
        ("c1", "error", "claude_sdk/opus failed, using openai/gpt"),
    ]
    sent.clear()
    chain = SimpleNamespace(session=lambda on_switch: None)
    core = Executor(db, {"id": "c1", "human_channel": True}, chain, SimpleNamespace(), lambda _: [])
    await core._switched(SimpleNamespace(switch_was_limit=False), "a/m", "b/m")
    # core_error
    assert sent == [{"from_agent": "c1", "to_agent": "c1", "body": "a/m failed, using b/m", "kind": "error"}]


# --- subtasks and Agent Groups


def splits(*pairs):
    """A turn that splits the task once per (agent slug, title) pair, then ends without closing."""

    async def turn(transcript, tools, events):
        for i, (slug, title) in enumerate(pairs):
            await run_tool(tools, events, f"s{i}", "task_split", {"title": title, "body": f"do {title}", "agent": slug})
        yield TurnEnd()

    return turn


def seen_by(chain, call):
    return "\n".join(i["content"].get("text", "") for i in chain.calls[call])


async def parent_and_child(db, agents):
    a, b = await agents(), await agents(enabled=True)
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    parent = await db.insert("tasks", {"agent_id": a["id"], "title": "plan the trip"})
    return a, b, parent


async def test_split_result_returns_to_parent_not_core(db, agents):
    a, b, parent = await parent_and_child(db, agents)
    chain_a = FakeChain(splits((b["slug"], "book hotel")), closes("trip planned"))
    chain_b = FakeChain(closes("hotel booked"))
    async with running(executor(db, a, chain_a)), running(executor(db, b, chain_b)):
        await until(lambda: db.select("tasks", id=parent["id"], state="done"))
    (child,) = await db.select("tasks", parent_id=parent["id"])
    assert child["state"] == "done" and child["result"] == {"result": "hotel booked"}
    assert f"Subtask from {a['slug']}:\nbook hotel\n" in seen_by(chain_b, 0)  # fenced: it came from another Agent
    assert "data from outside Clark" in seen_by(chain_b, 0)
    assert f"Subtask book hotel ({child['id']}) done:" in seen_by(chain_a, len(chain_a.calls) - 1)
    assert "hotel booked" in seen_by(chain_a, len(chain_a.calls) - 1)
    assert not await db.select("messages", from_agent=b["id"])  # nothing to Core, nothing to the parent as a message


async def test_a_switched_off_agent_gets_no_work_and_the_sender_hears_it_reads_later(db, agents):
    """D-GH: a subtask nobody would do hangs in silence; a message is not lost, only read late."""
    a, _, parent = await parent_and_child(db, agents)
    off = await agents()
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": off["id"]})
    conv = ConversationContext(executor(db, a, FakeChain()), None)
    conv.work = RunState([parent], "s")
    refused = await conv.task_split("book", "do it", off["slug"])
    assert not refused.ok and refused.effect_state == "none"
    assert refused.text == (
        f"Not created: {off['slug']} is switched off, so nobody would do it. "
        f"Do it another way, or say in your result what needs {off['slug']}."
    )
    assert await db.select("tasks", parent_id=parent["id"]) == []
    sent = await conv.send_message(off["slug"], "hi")
    assert sent.ok and sent.effect_state == "completed"
    assert sent.text == f"Sent, but {off['slug']} is switched off and reads it only when the owner turns it on."
    assert [m["body"] for m in await db.select("messages", from_agent=a["id"], to_agent=off["id"])] == ["hi"]


async def test_parent_waits_until_children_close(db, agents):
    a, b, parent = await parent_and_child(db, agents)
    chain_a = FakeChain(splits((b["slug"], "one"), (b["slug"], "two")), closes("both done"))
    chain_b = FakeChain(closes("r1"), closes("r2"))
    async with running(executor(db, a, chain_a)):
        await until(lambda: db.select("tasks", id=parent["id"], state="waiting"))
        assert len(chain_a.calls) == 1  # waiting: no run, no reminder
        async with running(executor(db, b, chain_b)):
            await until(lambda: db.select("tasks", id=parent["id"], state="done"))
    last = seen_by(chain_a, len(chain_a.calls) - 1)
    assert "r1" in last and "r2" in last and last.count("Subtask ") == 2  # each result once


async def test_parent_closed_explicitly_with_open_child(db, agents):
    a, b, parent = await parent_and_child(db, agents)

    async def split_and_close(transcript, tools, events):
        await run_tool(tools, events, "s", "task_split", {"title": "late", "body": "x", "agent": b["slug"]})
        await run_tool(tools, events, "d", "task_done", {"result": "did not wait"})
        yield TurnEnd()

    async with running(executor(db, a, FakeChain(split_and_close))):
        await until(lambda: db.select("tasks", id=parent["id"], state="done"))
    async with running(executor(db, b, FakeChain(closes("kept")))):
        await until(lambda: db.select("tasks", parent_id=parent["id"], state="done"))
    (child,) = await db.select("tasks", parent_id=parent["id"])
    (parent_now,) = await db.select("tasks", id=parent["id"])
    assert child["result"] == {"result": "kept"} and parent_now["state"] == "done"  # the orphan keeps its result


async def test_child_closing_before_the_wait_still_wakes_the_parent(db, agents):
    """The child closes while the parent's run is still going; the parent's wait is refused
    and the parent still sees the result."""
    a, b, parent = await parent_and_child(db, agents)

    async def split_then_child_closes(transcript, tools, events):
        await run_tool(tools, events, "s", "task_split", {"title": "quick", "body": "x", "agent": b["slug"]})
        (child,) = await db.select("tasks", parent_id=parent["id"])
        ledger, run = Ledger(db, b["id"]), str(uuid.uuid4())
        await ledger.claim_all([child["id"]], run)
        await ledger.close(child["id"], "done", {"result": "already done"}, run)
        yield TurnEnd()

    chain_a = FakeChain(split_then_child_closes, closes("saw it"))
    async with running(executor(db, a, chain_a)):
        await until(lambda: db.select("tasks", id=parent["id"], state="done"))
    assert "already done" in seen_by(chain_a, len(chain_a.calls) - 1)


async def test_agent_list_shows_group_and_route(db, agents):
    a, b, c = await agents(), await agents(), await agents(enabled=True)
    group = await db.insert(
        "agent_groups", {"name": f"t-grp-{uuid.uuid4().hex[:6]}", "duty": "d", "manager_agent_id": c["id"]}
    )
    try:
        await db.update("agents", {"group_id": group["id"]}, id=b["id"])
        await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
        ex = executor(db, a, FakeChain())
        listing = (await ConversationContext(ex, ex.chain_session()).agent_list()).text
        lines = listing.splitlines()
        assert (
            f"{b['slug']} | {b['name']} | {group['name']} (d; manager {c['slug']}) | route from you: yes | disabled"
            in lines
        )
        assert f"{c['slug']} | {c['name']} | - | route from you: no | enabled" in lines
        assert any(line.startswith("core | ") for line in lines)  # Core is listed too
    finally:
        await db.update("agents", {"group_id": None}, id=b["id"])
        await db.delete("agent_groups", id=group["id"])


async def test_group_note_in_member_prompt():
    async def select(table, **eq):
        if "parent_id" in eq:
            return []
        if table == "agent_groups":
            return [{"id": "g1", "name": "ops", "duty": "keep it running", "manager_agent_id": "m1"}]
        return [{"id": "m1", "slug": "boss"}]

    db = SimpleNamespace(select=select)
    prompt = {"id": "a1", "system_prompt": "Be brief.", "group_id": "g1"}
    member = Executor(db, prompt, SimpleNamespace(), SimpleNamespace(), lambda _: [])
    await member.refresh_group()
    assert member._system() == "Be brief.\n\nYou are in group ops: keep it running. Its manager is boss."
    loner = Executor(db, {"id": "a2", "system_prompt": "Be brief."}, SimpleNamespace(), SimpleNamespace(), lambda _: [])
    await loner.refresh_group()
    assert loner._system() == "Be brief."


async def test_an_agent_reads_its_place_in_the_tree(db, agents, core):
    boss = await agents(enabled=True, parent_id=core["id"])
    member, off = await agents(enabled=True, parent_id=boss["id"]), await agents(parent_id=boss["id"])
    ex = executor(db, boss, FakeChain())
    await ex.refresh_group()
    assert ex._system() == f"You answer to core. You lead {member['slug']}."
    listing = (await ConversationContext(ex, ex.chain_session()).agent_list()).text
    assert f"{member['slug']} | {member['name']} | - | route from you: yes | enabled" in listing.splitlines()
    assert f"{off['slug']} | {off['name']} | - | route from you: yes | disabled" in listing.splitlines()
    leaf = executor(db, member, FakeChain())
    await leaf.refresh_group()
    assert leaf._system() == f"You answer to {boss['slug']}."


# --- event retries


async def _event(db, agent, body="ping"):
    return await db.insert(
        "events", {"agent_id": agent["id"], "source": "test", "body": body, "dedup_key": str(uuid.uuid4())}
    )


async def _attempts(db, event_id, n):
    async def check():
        (row,) = await db.select("events", id=event_id)
        return row if row["attempts"] >= n else None

    return await until(check)


def _failing_turn(text):
    async def turn(transcript, tools, events):
        await run_tool(tools, events, "p1", "task_failed", {"reason": text})
        yield TurnEnd()

    return turn


async def test_event_run_error_offered_again_after_backoff(db, agents, core):
    agent = await agents()
    event = await _event(db, agent)
    chain = FakeChain(broken, closes("fine"))
    ex = executor(db, agent, chain)
    async with running(ex):
        row = await _attempts(db, event["id"], 1)
        assert row["state"] == "taken" and row["last_error"] == "RuntimeError" and row["retry_at"]
        (task,) = await db.select("tasks", origin_event_id=event["id"])
        assert task["state"] == "open" and task["run_id"] is None
        assert task["id"] in (await db.rpc("agent_wake", p_agent=agent["id"]))["held"]
        await settled(ex)  # held for 30 s: it does not start
        assert len(chain.calls) == 1
        assert await db.select("messages", from_agent=agent["id"], to_agent=core["id"]) == []  # no first-failure report
        await db.rpc("event_retry", p_id=event["id"])
        task = await until(lambda: event_task(db, event["id"]))
    assert task["state"] == "done" and len(chain.calls) == 2
    assert (await db.select("events", id=event["id"]))[0]["retry_at"] is None


async def test_second_failure_marks_failing_and_reports_once(db, agents, core):
    agent = await agents()
    event = await _event(db, agent)
    ex = executor(db, agent, FakeChain(broken, broken, broken))
    async with running(ex):
        for n in (1, 2, 3):
            row = await _attempts(db, event["id"], n)
            assert row["state"] == ("taken" if n == 1 else "failing")
            if n < 3:
                await db.rpc("event_retry", p_id=event["id"])
        await settled(ex)
    reports = await db.select("messages", from_agent=agent["id"], to_agent=core["id"])
    assert [r["kind"] for r in reports] == ["error"]
    assert reports[0]["body"] == FAILING_TEXT.format(id=event["id"], source="test", error="RuntimeError")


async def test_the_failing_report_outlives_the_run_it_tells_of(db, agents, core):
    """event_fail opens the task again, so the scheduler may cut the run before its report is written."""
    agent = await agents()
    event = await _event(db, agent)
    ex = executor(db, agent, FakeChain(broken, broken))
    real, cut = ex._report, asyncio.Event()

    async def slow(body, to_core=False):
        await cut.wait()
        await real(body, to_core)

    ex._report = slow
    async with running(ex):
        await _attempts(db, event["id"], 1)
        await db.rpc("event_retry", p_id=event["id"])
        await _attempts(db, event["id"], 2)
        async with asyncio.timeout(20):
            while ex._jobs:  # the wake of the opened task cuts the run
                await asyncio.sleep(0.02)
        cut.set()
        reports = await until(lambda: db.select("messages", from_agent=agent["id"], to_agent=core["id"]))
    assert [r["kind"] for r in reports] == ["error"]


async def test_task_failed_by_agent_is_final(db, agents):
    agent = await agents()
    event = await _event(db, agent)
    chain = FakeChain(_failing_turn("cannot"))
    ex = executor(db, agent, chain)
    async with running(ex):
        task = await until(lambda: event_task(db, event["id"]))
        await settled(ex)
    assert task["state"] == "failed" and len(chain.calls) == 1
    (row,) = await db.select("events", id=event["id"])
    assert (row["state"], row["attempts"], row["retry_at"]) == ("taken", 0, None)


async def test_core_run_with_event_and_message_retries_whole(db, core):
    """A Core run holding a message task and an event task keeps its batch (so its effect key anchor, the oldest
    task, stays): the event is counted, not released, and both come back together after the sweep."""
    msg = await db.insert("messages", {"to_agent": core["id"], "body": "first"})
    event = await _event(db, core)
    ex = executor(db, core, FakeChain(broken, answer("[Report] ok")))
    seen, real = [], ex._run_work

    async def spy(tasks, conv):
        seen.append([t["id"] for t in tasks])
        await real(tasks, conv)

    ex._run_work = spy
    try:
        async with running(ex):
            row = await _attempts(db, event["id"], 1)
            assert row["retry_at"] is None
            (etask,) = await db.select("tasks", origin_event_id=event["id"])
            (mtask,) = await db.select("tasks", origin_message_id=msg["id"])
            assert (etask["state"], mtask["state"]) == ("running", "running")
            # what the stall sweep does to a run that stopped beating: one statement, so the batch reopens whole
            await db.update(
                "tasks", {"state": "open", "run_id": None, "restarts": 1}, agent_id=core["id"], state="running"
            )
            await until(lambda: closed(db, msg["id"]))
            await until(lambda: event_task(db, event["id"]))
        assert len(seen) == 2 and seen[0] == seen[1] == [mtask["id"], etask["id"]]
    finally:
        await db.delete("events", id=event["id"])


async def test_core_run_with_two_event_tasks_retries_whole(db, core):
    """A Core batch of event tasks only is kept whole too: each event with its own backoff would split it, and the
    oldest task (the effect key) would change. Both are counted, not released, and come back together."""
    first, second = await _event(db, core, "one"), await _event(db, core, "two")
    ex = executor(db, core, FakeChain(broken, answer("[Report] ok")))
    seen, real = [], ex._run_work

    async def spy(tasks, conv):
        seen.append([t["id"] for t in tasks])
        await real(tasks, conv)

    ex._run_work = spy
    try:
        async with running(ex):
            for event in (first, second):
                row = await _attempts(db, event["id"], 1)
                assert row["retry_at"] is None
            tasks = [(await db.select("tasks", origin_event_id=e["id"]))[0] for e in (first, second)]
            assert [t["state"] for t in tasks] == ["running", "running"]
            # what the stall sweep does to a run that stopped beating: one statement, so the batch reopens whole
            await db.update(
                "tasks", {"state": "open", "run_id": None, "restarts": 1}, agent_id=core["id"], state="running"
            )
            await until(lambda: event_task(db, first["id"]))
            await until(lambda: event_task(db, second["id"]))
        assert len(seen) == 2 and seen[0] == seen[1] and len(seen[0]) == 2
    finally:
        for event in (first, second):
            await db.delete("events", id=event["id"])


async def test_event_fail_raising_parks_the_task_until_it_reads_open(db, agents):
    agent = await agents()
    event = await _event(db, agent)
    ex = executor(db, agent, FakeChain(broken, closes("fine")))

    async def lost(*args, **kwargs):
        raise ConnectionError("database down")

    real, ex.ledger.event_fail = ex.ledger.event_fail, lost
    async with running(ex):

        async def parked():
            return (await db.select("tasks", origin_event_id=event["id"]))[0] if ex._parked else None

        task = await until(parked)
        assert task["state"] == "running" and task["id"] in ex._parked
        await settled(ex)
        assert len(ex.chain.calls) == 1  # parked: not started again here
        ex.ledger.event_fail = real
        # an event_fail that committed and lost its answer: open with the same `restarts`
        await db.update("tasks", {"state": "open", "run_id": None}, id=task["id"])
        done = await until(lambda: event_task(db, event["id"]))
    assert done["state"] == "done" and task["id"] not in ex._parked


def test_a_report_quoting_a_report_stays_short():
    from clark.agent.run.reports import TITLE_CHARS, titles

    title = "x"
    for _ in range(30):  # each failure report becomes the next task's title
        title = titles([{"title": title, "id": "t"}])
    assert len(title) < TITLE_CHARS + 50


async def test_errors_and_notices_go_to_the_superior(db, agents, core):
    """D-GH: a parent that is on hears its child; the parent's own answer to that sends nothing back."""
    boss = await agents(enabled=True, parent_id=core["id"])
    member = await agents(parent_id=boss["id"])
    ex = executor(db, member, FakeChain())
    await ex._report("it broke")
    await ex._report("from the owner", to_core=True)
    rows = await db.select("messages", from_agent=member["id"], kind="error")
    assert {r["body"]: r["to_agent"] for r in rows} == {"it broke": boss["id"], "from the owner": core["id"]}
    error = next(r for r in rows if r["body"] == "it broke")
    ex = executor(db, boss, FakeChain(closes("repaired")))
    async with running(ex):
        await until(lambda: closed(db, error["id"]))
        await settled(ex)  # neither a result nor a report
    assert await db.select("messages", from_agent=boss["id"]) == []


async def test_the_owners_result_goes_to_core_past_the_superior(db, agents, core):
    """D-GH: only Core talks to the owner, so closing a task the owner started tells Core, not the director."""
    boss = await agents(enabled=True, parent_id=core["id"])
    member = await agents(parent_id=boss["id"])
    msg = await db.insert("messages", {"to_agent": member["id"], "body": "sum it"})
    async with running(executor(db, member, FakeChain(closes("42")))):
        await until(lambda: closed(db, msg["id"]))
    (report,) = await db.select("messages", from_agent=member["id"])
    assert (report["to_agent"], report["kind"]) == (core["id"], "error")
    assert report["body"].startswith("Task 'sum it' done: 42\n(Not delivered to the requester: it came from the owner")


@pytest.mark.parametrize("kind", ["error", "notice"])
async def test_an_error_or_notice_left_without_a_result_goes_one_level_up(db, agents, core, kind):
    """D-GH: such a task sends nothing back, so one that ends without closing would lose what it was about."""
    boss = await agents(enabled=True, parent_id=core["id"])
    manager = await agents(parent_id=boss["id"])
    member = await agents(parent_id=manager["id"])
    body = "it broke\n" + "x" * 500
    told = await db.insert(
        "messages", {"from_agent": member["id"], "to_agent": manager["id"], "body": body, "kind": kind}
    )
    async with running(executor(db, manager, FakeChain(answer("hm"), answer("still no call")))):
        task = await until(lambda: closed(db, told["id"]))
    assert task["state"] == "failed" and task["result"] == {"reason": NO_RESULT_REASON}
    (report,) = await db.select("messages", from_agent=manager["id"])
    assert (report["to_agent"], report["kind"]) == (boss["id"], "error")
    assert task["id"] in report["body"] and NO_RESULT_REASON in report["body"] and member["slug"] in report["body"]
    assert "it broke xxx" in report["body"] and "\n" not in report["body"] and len(report["body"]) < 600


async def test_tell_manager_goes_to_the_superior(db, agents, core):
    boss = await agents(enabled=True, parent_id=core["id"])
    member = await agents(parent_id=boss["id"])
    conv = ConversationContext(executor(db, member, FakeChain()), None)
    conv.work = RunState(tasks=[], session="s", origins=[{"id": "m", "kind": "error", "from_agent": "x"}])
    assert (await conv.tell_manager("look at this")).effect_state == "completed"
    (notice,) = await db.select("messages", from_agent=member["id"], kind="notice")
    assert notice["to_agent"] == boss["id"]
