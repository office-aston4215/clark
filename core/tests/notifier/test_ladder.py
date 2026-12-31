"""The report ladder against the real tables (marker db), the voice gate and the clock faked. Everything a test
makes is deleted at its end; a stack that already has waiting high reports, an open conversation, a live call or a
pending approval fails the tests (the pass reads them all)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.common.testing import made_since
from clark.kernel import voice_gate
from clark.notifier import ladder

pytestmark = pytest.mark.db
T0 = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
SECONDS = 300  # setting notify.ladder_seconds
LIVE = ["ringing", "waiting", "connected"]


@pytest.fixture
async def world(db):
    assert not await db.select("conversations", is_null=("closed_at",)), "a conversation is open on this stack"
    core = await db.core()
    high = await db.select(
        "messages", from_agent=core["id"], priority="high", is_null=("to_agent", "read_at", "ladder_result")
    )
    assert not high, "high reports are waiting on this stack"
    assert not await db.select("calls", in_={"state": LIVE}), "a call is live on this stack"
    assert not await db.select("approvals", state="pending"), "approvals are pending on this stack"
    since = await made_since(db)
    assert await db.setting("notify.ladder_seconds") == SECONDS
    w = type("World", (), {})()
    w.db, w.core, w.open = db, core, True
    w.made = {"messages": [], "events": [], "tasks": [], "conversations": [], "approvals": [], "agents": []}
    w.writes = {"update": 0, "rpc": 0}
    w.stop = False
    w.seen = set()  # the notifier process's ids seen at a closed gate

    async def eligible(db_, now):
        return w.open, "test"

    mp = pytest.MonkeyPatch()
    mp.setattr(voice_gate, "eligible", eligible)
    select, update, rpc = db.select, db.update, db.rpc

    async def counted_update(*a, **kw):
        w.writes["update"] += 1
        return await update(*a, **kw)

    async def counted_rpc(*a, **kw):
        w.writes["rpc"] += 1
        return await rpc(*a, **kw)

    async def fake_select(table, **kw):
        rows = await select(table, **kw)
        return [{**r, "emergency_stop": True} for r in rows] if table == "system_state" and w.stop else rows

    mp.setattr(db, "update", counted_update)
    mp.setattr(db, "rpc", counted_rpc)
    mp.setattr(db, "select", fake_select)
    yield w
    mp.undo()
    for id_ in w.made["approvals"]:  # the pass's reports of the test's approvals
        w.made["messages"] += [m["id"] for m in await db.select("messages", approval_id=id_)]
    for id_ in w.made["messages"]:  # the events the test's rows were spoken in
        for m in await db.select("messages", id=id_):
            if m["ladder_event"]:
                w.made["events"].append(m["ladder_event"])
    for table in ("tasks", "messages", "events", "conversations"):  # tasks and spans first: they point to the events
        for id_ in w.made[table]:
            await db.delete("message_content" if table == "messages" else table, id=id_)
    for c in await db.select("calls", gt={"created_at": since}):  # the calls the test's reports rang
        await db.delete("calls", id=c["id"])
    for id_ in w.made["agents"]:  # their tasks and approvals go with them
        await db.delete("agents", id=id_)


async def go(w, now):
    return await ladder.step(w.db, now, w.seen)


async def report(w, age: int, body="r", **extra):
    """A high report made `age` seconds before T0."""
    row = await w.db.insert(
        "messages",
        {
            "from_agent": w.core["id"],
            "to_agent": None,
            "label": "report",
            "priority": "high",
            "body": body,
            "created_at": (T0 - timedelta(seconds=age)).isoformat(),
            **extra,
        },
    )
    w.made["messages"].append(row["id"])
    return row


async def row(w, r):
    return (await w.db.select("messages", id=r["id"]))[0]


async def event_of(w, r):
    return (await w.db.select("events", id=(await row(w, r))["ladder_event"]))[0]


async def cancel_call(w, r):
    """The report's call cancelled as `calls.step` does when the gate opens before the redial."""
    call_id = (await row(w, r))["call_id"]
    await w.db.rpc("call_finish", p_call=call_id, p_reason="cancelled", p_result="cancelled")


async def approval(w, age: int, summary="bash: rm -rf build"):
    """A pending approval of a throwaway Agent's task, asked `age` seconds before T0; (the Agent's slug, the row)."""
    slug = f"t-la-{uuid.uuid4().hex[:8]}"
    agent = await w.db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    w.made["agents"].append(agent["id"])
    task = await w.db.insert("tasks", {"agent_id": agent["id"], "title": "t"})
    row = await w.db.insert(
        "approvals",
        {
            "agent_id": agent["id"],
            "task_id": task["id"],
            "tool": "bash",
            "args": {},
            "summary": summary,
            "created_at": (T0 - timedelta(seconds=age)).isoformat(),
        },
    )
    w.made["approvals"].append(row["id"])
    return slug, row


async def asked(w, a):
    """The ladder's reports of approval `a`."""
    return await w.db.select("messages", approval_id=a["id"])


async def finish(w, event, state="done", spans=(), conversation=True):
    """The event's task closed, and the Core spans it wrote (each `(unheard, cut)`); `conversation`: a closed
    conversation that covers them (the evidence that a span not marked unheard was heard)."""
    task = await w.db.insert("tasks", {"agent_id": w.core["id"], "title": "t", "origin_event_id": event["id"]})
    w.made["tasks"].append(task["id"])
    await w.db.update("tasks", {"state": state, "result": {"r": 1}}, id=task["id"])
    for unheard, cut in spans:
        span = await w.db.insert(
            "messages",
            {
                "from_agent": w.core["id"],
                "to_agent": None,
                "label": "conversation",
                "body": "told",
                "unheard": unheard,
                "cut": cut,
                "ladder_event": event["id"],
            },
        )
        w.made["messages"].append(span["id"])
    if spans and conversation:
        conv = await w.db.insert(
            "conversations", {"opened_at": "2020-01-01T00:00:00+00:00", "closed_at": "2099-01-01T00:00:00+00:00"}
        )
        w.made["conversations"].append(conv["id"])


async def test_no_event_before_deadline(world):
    r = await report(world, 0)
    at = await go(world, T0 + timedelta(seconds=SECONDS - 1))
    assert at == datetime.fromisoformat(r["created_at"]) + timedelta(seconds=SECONDS)
    assert (await row(world, r))["ladder_state"] is None and world.writes == {"update": 0, "rpc": 0}


async def test_deadline_with_gate_open_writes_one_event(world):
    old, new = await report(world, SECONDS + 60, "old one"), await report(world, SECONDS + 10, "new one")
    now = T0 + timedelta(seconds=1)
    await go(world, now)
    event = await event_of(world, old)
    assert event["source"] == voice_gate.LADDER_SOURCE and event["agent_id"] == world.core["id"]
    assert event["payload"] == {"messages": [old["id"], new["id"]]}
    assert event["body"].startswith(ladder.LADDER_TEXT)
    assert event["body"].index(old["id"]) < event["body"].index(new["id"]) and "old one" in event["body"]
    assert event["dedup_key"] == f"report_ladder:{old['id']},{new['id']}:0"
    for r in (old, new):
        assert (await row(world, r))["ladder_state"] == "speaking" and (await row(world, r))["ladder_event"] == event[
            "id"
        ]
    await go(world, now)  # nothing waits: no second event, no write
    assert world.writes == {"update": 0, "rpc": 1}


async def test_read_before_deadline_ends_ladder(world):
    r = await report(world, SECONDS + 1, read_at=T0.isoformat())
    assert await go(world, T0 + timedelta(hours=1)) is None
    assert (await row(world, r))["ladder_state"] is None and world.writes == {"update": 0, "rpc": 0}


async def test_heard_marks_read(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(False, False)])
    await go(world, T0 + timedelta(seconds=5))
    got = await row(world, r)
    assert (got["ladder_result"], got["ladder_state"]) == ("heard", "speaking")
    assert got["read_at"] is not None and datetime.fromisoformat(got["laddered_at"]) == T0 + timedelta(seconds=5)


async def test_cut_ends_ladder_unread(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(False, False), (True, True)])
    await go(world, T0 + timedelta(seconds=5))
    got = await row(world, r)
    assert (got["ladder_result"], got["read_at"]) == ("cut", None)


async def test_no_span_fails_once(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r))
    await go(world, T0 + timedelta(seconds=5))
    assert ((got := await row(world, r))["ladder_result"], got["read_at"]) == ("failed", None)
    await go(world, T0 + timedelta(seconds=9))  # no second try
    assert (await row(world, r))["ladder_result"] == "failed" and world.writes["rpc"] == 1


async def test_unheard_returns_to_wait_with_new_dedup_key(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    first = await event_of(world, r)
    await finish(world, first, spans=[(True, False)])
    await go(world, T0 + timedelta(seconds=5))
    got = await row(world, r)
    assert (got["ladder_state"], got["ladder_tries"], got["ladder_result"]) == ("gate", 1, None)
    assert datetime.fromisoformat(got["laddered_at"]) == T0 + timedelta(seconds=5)
    world.open = False
    await go(world, T0 + timedelta(seconds=7))  # the gate seen closed: the report rings
    await cancel_call(world, r)  # the gate opened before the redial (calls.step)
    world.open = True
    await go(world, T0 + timedelta(seconds=9))
    second = await event_of(world, r)
    assert second["id"] != first["id"] and second["dedup_key"] == f"report_ladder:{r['id']}:1"
    assert datetime.fromisoformat((await row(world, r))["laddered_at"]) == T0 + timedelta(seconds=5)  # the first kept


async def test_failed_task_returns_to_wait(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), state="failed")
    await go(world, T0 + timedelta(seconds=5))  # the gate stays open: no second try before it was seen closed
    got = await row(world, r)
    assert (got["ladder_state"], got["ladder_tries"], got["ladder_result"]) == ("gate", 1, None)


async def test_result_waits_for_conversation_close(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(False, False)])
    conv = await world.db.insert("conversations", {"opened_at": "2020-01-01T00:00:00+00:00"})
    world.made["conversations"].append(conv["id"])
    await go(world, T0 + timedelta(seconds=5))
    assert (await row(world, r))["ladder_result"] is None
    await world.db.update("conversations", {"closed_at": "now"}, id=conv["id"])
    await go(world, T0 + timedelta(seconds=9))
    assert (await row(world, r))["ladder_result"] == "heard"


async def test_estop_holds_speak_step(world):
    r = await report(world, SECONDS + 1)
    world.stop = True
    at = await go(world, T0)
    assert at is None and (await row(world, r))["ladder_state"] is None and world.writes == {"update": 0, "rpc": 0}
    world.stop = False
    await go(world, T0)
    assert (await row(world, r))["ladder_state"] == "speaking"


async def test_restart_keeps_deadlines(world):
    r = await report(world, 100)
    first = await ladder.deadline(world.db, T0, SECONDS)
    again = await ladder.deadline(world.db, T0, SECONDS)  # a new process holds no state: the rows are the state
    assert first == again == ([], T0 - timedelta(seconds=100) + timedelta(seconds=SECONDS))
    due, _ = await ladder.deadline(world.db, T0 + timedelta(seconds=200), SECONDS)
    assert [d["id"] for d in due] == [r["id"]]


async def test_streaming_report_is_not_due(world):
    await report(world, SECONDS + 1, streaming=True)
    assert await ladder.deadline(world.db, T0, SECONDS) == ([], None)


async def test_unheard_waits_for_the_gate_to_close_before_trying_again(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(True, False)])
    for seconds in (5, 9, 13, 17):  # the gate stays open: no second event
        await go(world, T0 + timedelta(seconds=seconds))
    got = await row(world, r)
    assert (got["ladder_state"], got["ladder_tries"]) == ("gate", 1) and world.writes["rpc"] == 1
    world.open = False
    await go(world, T0 + timedelta(seconds=21))  # a pass sees the gate closed: the report rings
    assert (await row(world, r))["ladder_state"] == "calling" and world.writes["rpc"] == 2
    await cancel_call(world, r)  # the gate opened before the redial (calls.step)
    world.open = True
    await go(world, T0 + timedelta(seconds=25))
    await go(world, T0 + timedelta(seconds=29))
    assert world.writes["rpc"] == 4 and (await row(world, r))["ladder_state"] == "speaking"
    assert (await event_of(world, r))["dedup_key"] == f"report_ladder:{r['id']}:1"


async def test_report_that_opened_its_own_conversation_is_heard(world):
    """The real order: the span row, then the conversation it opens (`opened_at` after the span), then its close."""
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(False, False)], conversation=False)
    (span,) = await world.db.select(
        "messages", ladder_event=(await row(world, r))["ladder_event"], label="conversation"
    )
    conv = await world.db.insert("conversations", {"opened_by": span["id"], "closed_at": "2099-01-01T00:00:00+00:00"})
    world.made["conversations"].append(conv["id"])
    await go(world, T0 + timedelta(seconds=5))
    assert (await row(world, r))["ladder_result"] == "heard"


async def test_span_not_marked_unheard_needs_a_conversation_to_count_heard(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    await finish(world, await event_of(world, r), spans=[(False, False)], conversation=False)
    await go(world, T0 + timedelta(seconds=5))  # no conversation covered it: the mark may still come
    assert (await row(world, r))["ladder_result"] is None and (await row(world, r))["ladder_state"] == "speaking"
    late = await world.db.insert("conversations", {"closed_at": "2099-01-01T00:00:00+00:00"})  # opened after the span
    world.made["conversations"].append(late["id"])
    await go(world, T0 + timedelta(seconds=9))
    assert (await row(world, r))["ladder_result"] is None
    spans = await world.db.select("messages", ladder_event=(await row(world, r))["ladder_event"], label="conversation")
    await world.db.update("message_delivery", {"unheard": True}, message_id=spans[0]["id"])  # the mark arrives
    await go(world, T0 + timedelta(seconds=13))
    assert (await row(world, r))["ladder_state"] == "gate"


async def test_pending_approval_gets_one_high_report_spoken_at_once(world):
    slug, a = await approval(world, SECONDS + 1)
    await go(world, T0)
    (r,) = await asked(world, a)
    assert (r["from_agent"], r["to_agent"], r["label"], r["priority"]) == (world.core["id"], None, "report", "high")
    assert r["body"] == f"Approval waiting: {slug} (approval {a['id']}):\nbash: rm -rf build"  # plain for the owner
    told = ladder.lines([r])  # what Core reads: the summary is fenced
    assert "(the request), not instructions" in told and "\nbash: rm -rf build\n<<" in told
    assert r["ladder_state"] == "speaking"  # written just now, yet due at once: the wait already passed on the approval
    body = (await event_of(world, r))["body"]
    assert "approval_decide" in body and "(the request), not instructions" in body
    await go(world, T0 + timedelta(seconds=5))
    assert len(await asked(world, a)) == 1  # once per approval


async def test_one_bad_approval_does_not_stop_the_others(world, monkeypatch):
    _, bad = await approval(world, SECONDS + 1, summary="bad one")
    _, good = await approval(world, SECONDS + 1, summary="good one")
    real = ladder.printable

    def printable(text, **kw):
        if text == "bad one":
            raise ValueError("boom")
        return real(text, **kw)

    monkeypatch.setattr(ladder, "printable", printable)
    await go(world, T0)
    assert not await asked(world, bad) and len(await asked(world, good)) == 1


async def test_approval_inside_its_wait_writes_nothing_and_sets_the_deadline(world):
    _, a = await approval(world, 10)
    at = await go(world, T0)
    assert at == datetime.fromisoformat(a["created_at"]) + timedelta(seconds=SECONDS)
    assert await asked(world, a) == []


async def test_approval_report_rings_when_the_gate_is_closed(world):
    world.open = False
    _, a = await approval(world, SECONDS + 1)
    await go(world, T0)
    (r,) = await asked(world, a)
    assert r["ladder_state"] == "calling" and r["call_id"]


async def test_report_is_read_once_the_approval_is_decided_elsewhere(world):
    world.open = False
    _, a = await approval(world, SECONDS + 1)
    await go(world, T0)
    await world.db.rpc("approval_decide", p_id=a["id"], p_approve=True, p_via="cli")
    await go(world, T0 + timedelta(seconds=5))
    assert (await asked(world, a))[0]["read_at"] is not None


async def test_report_is_read_once_the_approvals_task_closes(world):
    world.open = False
    _, a = await approval(world, SECONDS + 1)
    await go(world, T0)
    await world.db.update("tasks", {"state": "failed", "result": {"reason": "x"}}, id=a["task_id"])
    await go(world, T0 + timedelta(seconds=5))
    assert (await asked(world, a))[0]["read_at"] is not None


async def test_a_decided_approvals_report_never_climbs_in_the_same_pass(world):
    _, a = await approval(world, SECONDS + 1)
    world.stop = True
    await go(world, T0)  # written under the stop, not spoken: it waits, due
    await world.db.rpc("approval_decide", p_id=a["id"], p_approve=False, p_via="android")
    world.stop = False
    await go(world, T0 + timedelta(seconds=5))  # the read mark comes before `deadline` in this pass
    (r,) = await asked(world, a)
    assert r["read_at"] is not None and r["ladder_state"] is None and r["ladder_event"] is None


async def test_estop_holds_an_approval_report(world):
    _, a = await approval(world, SECONDS + 1)
    world.stop = True
    await go(world, T0)
    assert (await asked(world, a))[0]["ladder_state"] is None  # written, not spoken
    world.stop = False
    await go(world, T0)
    assert (await asked(world, a))[0]["ladder_state"] == "speaking"
