"""Core's voice paths against the live stack's real schema and triggers (D-I2): the span row Core inserts with its own
id, a cut's body/`cut` update and transcript trim, and the unheard marks. The `core` fixture removes what each test
adds (D-AW)."""

import uuid

import agent_rows
import pytest
from ledger_helpers import Stamped, core_cleanup, core_snapshot, open_one
from test_task_run import (
    FakeChain,
    _ladder_run,
    answer,
    closed,
    executor,
    running,
    seen_by,
    until,
)

from clark.agent.ledger import Ledger
from clark.agent.run.core_run import CORE_MARKERS, LADDER_NOTE, NO_LABEL_NOTE
from clark.agent.run.scheduler import Executor
from clark.agent.spans import CUT_MARK, CUT_NOTE
from clark.providers.base import (
    TextDelta,
    TurnEnd,
    run_tool,
)

agents = agent_rows.agents  # the fixture, shared
core = agent_rows.core  # the fixture, shared

pytestmark = pytest.mark.db


async def run(db, core_row, text, send=None, **cols):
    """One Core run answering an owner message with `text`; `voice` is not connected (or `send` stands in for the
    link). Returns the executor and the run's one span row."""
    ex = Executor(db, core_row, FakeChain(answer(text)), Ledger(db, core_row["id"]), lambda _: [])
    if send:
        ex.core_run.voice.send = send
    msg = await db.insert("messages", {"to_agent": core_row["id"], "body": "hi", **cols})
    (task,) = await db.select("tasks", id=await open_one(ex.ledger, "hi", origin_message_id=msg["id"]))
    await ex._run_work([task], ex.core_run.conv)
    (row,) = await db.select("messages", from_agent=core_row["id"], thread_id=msg["thread_id"])
    return ex, row


async def test_cut_writes_body_and_item(db, core):
    ex, row = await run(db, core, "[Conversation] Hello there.")
    assert (row["body"], row["streaming"], row["unheard"]) == ("Hello there.", False, False)  # typed: read in chat
    await ex.core_run.cut(uuid.UUID(row["id"]), 5)
    (row,) = await db.select("messages", id=row["id"])
    assert (row["body"], row["cut"]) == ("Hello" + CUT_MARK, True)
    session = await ex.session(None)
    last = (await db.select("transcript_items", order="id", session_id=session))[-2:]
    items = [(i["role"], i["content"].get("text")) for i in last]
    assert items == [("assistant", "[Conversation] Hello"), ("system", CUT_NOTE.format(heard="Hello"))]


@pytest.mark.parametrize("lost", ["start", "end"])
async def test_lost_span_marked_unheard_live(db, core, lost):
    """An answer to spoken words whose start (voice down) or end (the link dropped) never reached `voice`."""
    send = None if lost == "start" else (lambda message: getattr(message, "start", True))
    _, row = await run(db, core, "[Conversation] Hi there.", send=send, spoken=True)
    assert (row["body"], row["streaming"], row["unheard"], row["cut"]) == ("Hi there.", False, True, False)


async def test_crashed_span_folded_at_start(db, core):
    """A span a crash left streaming gets its deltas joined to its body (span_finish) when Core starts."""
    row = await db.insert("messages", {"from_agent": core["id"], "body": "ab", "label": "report", "streaming": True})
    for seq, text in ((2, "ef"), (1, "cd")):
        await db.insert("message_spans", {"message_id": row["id"], "seq": seq, "text": text})

    async def folded():
        (now,) = await db.select("messages", id=row["id"])
        return now if not now["streaming"] else None

    async with running(executor(db, core, FakeChain())):
        now = await until(folded, timeout=20)
    assert now["body"] == "abcdef"
    assert await db.select("message_spans", message_id=row["id"]) == []


async def test_cut_edits_own_item_only(db, core):
    """Two assistant items hold the same text; cutting the earlier span edits the earlier item."""
    ex = Executor(db, core, FakeChain(), Ledger(db, core["id"]), lambda _: [])
    session = await ex.session(None)
    text = "[Conversation] Hello there."
    first, second = [await ex.ledger.append(session, "assistant", {"text": text}) for _ in range(2)]
    rows = [
        await db.insert(
            "messages",
            {"from_agent": core["id"], "body": "Hello there.", "label": "conversation", "item_id": item["id"]},
        )
        for item in (first, second)
    ]
    await ex.core_run.cut(uuid.UUID(rows[0]["id"]), 5)
    items = await db.select("transcript_items", session_id=session, role="assistant")
    now = {i["id"]: i["content"]["text"] for i in items}
    assert now[first["id"]] == "[Conversation] Hello" and now[second["id"]] == text


async def test_repeated_spans_cut_by_position(db, core):
    ex = Executor(db, core, FakeChain(), Ledger(db, core["id"]), lambda _: [])
    session = await ex.session(None)
    text = "[Conversation] Echo. [Conversation] Echo. "
    item = await ex.ledger.append(session, "assistant", {"text": text})
    first = await db.insert(
        "messages",
        {"from_agent": core["id"], "body": "Echo. ", "label": "conversation", "item_id": item["id"], "item_offset": 15},
    )
    second = await db.insert(
        "messages",
        {"from_agent": core["id"], "body": "Echo. ", "label": "conversation", "item_id": item["id"], "item_offset": 36},
    )
    await ex.core_run.cut(uuid.UUID(first["id"]), 2)
    (stored,) = await db.select("transcript_items", id=item["id"])
    assert stored["content"]["text"] == "[Conversation] Ec[Conversation] Echo. "
    assert stored["content"]["generated_text"] == text
    assert (await db.select("messages", id=second["id"]))[0]["item_offset"] == 32


async def test_core_fixture_keeps_live_session(db, core):
    # stands in for Core's live session; the fixture's own teardown removes it
    session = await db.insert("sessions", {"agent_id": core["id"], "provider": "fake", "model": "m", "state": "open"})
    item = {"session_id": session["id"], "role": "user"}
    old = await db.insert("transcript_items", {**item, "content": {"text": "old"}})
    before = await core_snapshot(db, core)
    await db.insert("transcript_items", {**item, "content": {"text": "new"}})
    await core_cleanup(db, core, before)
    left = {i["id"] for i in await db.select("transcript_items", session_id=session["id"])}
    assert left == {old["id"]}


async def test_limit_interrupted_span_stays_labelled(db, core):
    async def cut(transcript, tools, events):
        yield TextDelta("[Report] Hel")
        yield TurnEnd(interrupted=True)

    msg = await db.insert("messages", {"to_agent": core["id"], "body": "hi"})
    async with running(executor(db, core, FakeChain(cut, answer("lo.")))):
        await until(lambda: closed(db, msg["id"]))
    rows = await db.select("messages", from_agent=core["id"], thread_id=msg["thread_id"])
    assert [(r["label"], r["body"]) for r in rows] == [("report", "Hello.")]


async def test_no_label_triggers_safety_turn(db, core):
    chain = FakeChain(answer("thinking only"), answer("[Report] Done."))
    msg = await db.insert("messages", {"to_agent": core["id"], "body": "hello"})
    async with running(executor(db, core, chain)):
        await until(lambda: closed(db, msg["id"]))
    assert len(chain.calls) == 2
    assert chain.calls[1][-1] == {"role": "system", "content": {"text": Stamped(NO_LABEL_NOTE)}}
    assert chain.systems[0].endswith(CORE_MARKERS)
    rows = await db.select("messages", from_agent=core["id"], thread_id=msg["thread_id"])
    assert [(r["label"], r["body"]) for r in rows] == [("report", "Done.")]


async def test_span_row_streams_then_finishes(db, core):
    seen = []

    async def states(thread):
        rows = await db.select("messages", order="created_at", from_agent=core["id"], thread_id=thread)
        return [(r["body"], r["streaming"]) for r in rows]

    async def two_spans(transcript, tools, events):
        thread = (await db.select("messages", to_agent=core["id"], body="hi"))[-1]["thread_id"]
        yield TextDelta("[Report] one.")
        seen.append(await states(thread))  # the first span is open
        yield TextDelta("\n[Report:critical] two.")
        seen.append(await states(thread))  # the first ended with the second's start
        yield TurnEnd()

    msg = await db.insert("messages", {"to_agent": core["id"], "body": "hi"})
    async with running(executor(db, core, FakeChain(two_spans))):
        await until(lambda: closed(db, msg["id"]))
    assert seen == [[("one.", True)], [("one.\n", False), ("two.", True)]]
    rows = await db.select("messages", order="created_at", from_agent=core["id"], thread_id=msg["thread_id"])
    assert [(r["label"], r["body"], r["streaming"]) for r in rows] == [
        ("report", "one.\n", False),
        ("critical", "two.", False),
    ]


async def test_high_span_row_has_priority(db, core):
    msg = await db.insert("messages", {"to_agent": core["id"], "body": "hi"})
    async with running(executor(db, core, FakeChain(answer("[Report:high] x.")))):
        await until(lambda: closed(db, msg["id"]))
    rows = await db.select("messages", from_agent=core["id"], thread_id=msg["thread_id"])
    assert [(r["label"], r["priority"], r["body"]) for r in rows] == [("report", "high", "x.")]


async def test_ladder_turn_spans_carry_event(db, core):
    chain = FakeChain(answer("[Conversation] Tell it."))
    event, rows = await _ladder_run(db, core, chain)
    assert [(r["label"], r["ladder_event"]) for r in rows[-1:]] == [("conversation", event["id"])]
    assert len(chain.calls) == 1  # a spoken sentence: no reminder


async def test_ladder_turn_without_conversation_reminded_once(db, core):
    chain = FakeChain(answer("[Report] Only a report."), answer("[Report] Still no voice."))
    event, rows = await _ladder_run(db, core, chain)
    assert len(chain.calls) == 2 and chain.calls[1][-1] == {"role": "system", "content": {"text": Stamped(LADDER_NOTE)}}
    assert [r["ladder_event"] for r in rows[-2:]] == [event["id"], event["id"]]


async def test_core_gets_a_turn_for_a_subtask_that_closed_during_its_run(db, core, agents):
    """I1: Core's task would close with the answer written before the result existed; it gets one more turn."""
    b = await agents(enabled=True)
    await db.insert("agent_routes", {"from_agent": core["id"], "to_agent": b["id"]})

    async def split_then_child_closes(transcript, tools, events):
        yield TextDelta("[Report] Started.")
        await run_tool(tools, events, "s", "task_split", {"title": "quick", "body": "x", "agent": b["slug"]})
        (child,) = await db.select(
            "tasks", parent_id=(await db.select("tasks", agent_id=core["id"], state="running"))[0]["id"]
        )
        ledger, run = Ledger(db, b["id"]), str(uuid.uuid4())
        await ledger.claim_all([child["id"]], run)
        await ledger.close(child["id"], "done", {"result": "already done"}, run)
        yield TurnEnd()

    chain = FakeChain(split_then_child_closes, answer("[Report] The subtask is done."))
    msg = await db.insert("messages", {"to_agent": core["id"], "body": "do it"})
    async with running(executor(db, core, chain)):
        await until(lambda: closed(db, msg["id"]))
    assert len(chain.calls) == 2 and "already done" in seen_by(chain, 1)
    rows = await db.select("messages", from_agent=core["id"], thread_id=msg["thread_id"])
    assert any("The subtask is done." in r["body"] for r in rows)
