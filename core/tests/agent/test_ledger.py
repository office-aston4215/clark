import uuid

import pytest
from ledger_helpers import open_one, transcript
from postgrest.exceptions import APIError

from clark.agent.ledger import LeaseLost, Ledger

pytestmark = pytest.mark.db


@pytest.fixture
async def ledger(db):
    slug = f"t-ledger-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    yield Ledger(db, agent["id"])
    await db.delete("agents", id=agent["id"])  # cascades to tasks, sessions, items, calls


async def _session(db, ledger, task_id):
    row = await db.insert(
        "sessions",
        {"agent_id": ledger.agent_id, "task_id": task_id, "provider": "p", "model": "m", "state": "open"},
    )
    return row["id"]


async def _claim(ledger, task):
    run = str(uuid.uuid4())
    await ledger.claim_all([task], run)
    return run


async def test_unfinished_call_reported(db, ledger):
    task = await open_one(ledger, "t")
    session = await _session(db, ledger, task)
    run = await _claim(ledger, task)
    done = await ledger.begin_call(session, task, "read", effect=False, run=run)
    await ledger.end_call(done, {"ok": True}, run)
    open_call = await ledger.begin_call(session, task, "write", effect=True, run=run)
    assert [c["id"] for c in await ledger.unfinished_calls(task)] == [open_call]


async def test_close_requires_result(db, ledger):
    task = await open_one(ledger, "t")
    run = await _claim(ledger, task)
    for bad in (None, {}):
        with pytest.raises(ValueError):
            await ledger.close(task, "done", bad, run)
    await ledger.close(task, "done", {"summary": "ok"}, run)
    assert await ledger.open([]) == []


async def test_open_lists_running_tasks(db, ledger):
    task = await open_one(ledger, "t")
    await _claim(ledger, task)
    rows = await ledger.open([])
    assert [(r["id"], r["state"]) for r in rows] == [(task, "running")]


async def test_transcript_is_the_current_segment_of_the_newest_session(db, ledger):
    task = await open_one(ledger, "t")
    s1, s2 = await _session(db, ledger, task), await _session(db, ledger, task)
    await ledger.append(s1, "user", {"text": "other session"})
    await ledger.append(s2, "user", {"text": "a"})
    await ledger.append(s2, "assistant", {"text": "b"})
    assert [i["content"]["text"] for i in await transcript(db, task)] == ["a", "b"]  # segment 0: no segment row yet
    await db.insert("session_segments", {"session_id": s2, "seq": 1, "summary": "s"})
    await ledger.append(s2, "user", {"text": "c"})  # the trigger puts it in segment 1
    assert [i["content"]["text"] for i in await transcript(db, task)] == ["c"]


async def test_select_in_empty_list_sends_nothing(db, monkeypatch):
    monkeypatch.setattr(db, "client", None)  # any request would fail
    assert await db.select("events", in_={"id": []}) == []


async def test_reads_page_past_one_page(db, ledger, monkeypatch):
    monkeypatch.setattr("clark.kernel.db.PAGE_ROWS", 2)
    task = await open_one(ledger, "t")
    session = await _session(db, ledger, task)
    run = await _claim(ledger, task)
    for n in range(5):
        await ledger.append(session, "user", {"text": str(n)})
        await ledger.begin_call(session, task, f"tool{n}", effect=True, run=run)
    items = await transcript(db, task)
    assert [i["content"]["text"] for i in items] == ["0", "1", "2", "3", "4"]
    assert len(await ledger.unfinished_calls(task)) == 5


async def test_open_is_idempotent_per_origin(db, ledger):
    msg = await db.insert("messages", {"to_agent": ledger.agent_id, "body": "once"})
    event = await db.insert(
        "events", {"agent_id": ledger.agent_id, "source": "test", "body": "once", "dedup_key": str(uuid.uuid4())}
    )
    items = [
        {"title": "first", "origin_message_id": msg["id"]},
        {"title": "second", "origin_event_id": event["id"]},
    ]
    rows = await ledger.open(items)
    assert [r["title"] for r in rows] == ["first", "second"]
    assert [r["id"] for r in await ledger.open(items)] == [r["id"] for r in rows]  # nothing new
    assert await ledger.open([]) == rows


async def test_claim_all_is_all_or_nothing(db, ledger):
    a, b, closed = [await open_one(ledger, t) for t in "abc"]
    run = str(uuid.uuid4())
    await ledger.claim_all([closed], run)
    await ledger.close(closed, "done", {"ok": True}, run)
    with pytest.raises(LookupError):
        await ledger.claim_all([a, closed], str(uuid.uuid4()))
    assert [t["state"] for t in await db.select("tasks", id=a)] == ["open"]
    other = str(uuid.uuid4())
    await ledger.claim_all([a, b], other)
    rows = await db.select("tasks", agent_id=ledger.agent_id, state="running")
    assert sorted(r["id"] for r in rows) == sorted([a, b]) and {r["run_id"] for r in rows} == {other}


async def test_lost_updates_raise(db, ledger):
    task = await open_one(ledger, "t")
    session = await _session(db, ledger, task)
    run = await _claim(ledger, task)
    call = await ledger.begin_call(session, task, "read", effect=False, run=run)
    await ledger.end_call(call, {"n": 1}, run)
    with pytest.raises(LookupError):
        await ledger.end_call(call, {"n": 2}, run)
    with pytest.raises(LookupError):
        await ledger.end_call(str(uuid.uuid4()), {}, run)
    with pytest.raises(LookupError):
        await ledger.claim_all([str(uuid.uuid4())], str(uuid.uuid4()))
    (row,) = await db.select("tool_calls", id=call)
    assert row["outcome"] == {"n": 1}


async def test_stale_run_cannot_beat_close_or_call(db, ledger):
    task = await open_one(ledger, "t")
    session = await _session(db, ledger, task)
    old = await _claim(ledger, task)
    await ledger.beat(task, old)
    call = await ledger.begin_call(session, task, "write", effect=True, run=old)
    await db.update("tasks", {"state": "open", "run_id": None}, id=task)  # what the sweep does, on this row only
    new = await _claim(ledger, task)
    with pytest.raises(LeaseLost):
        await ledger.beat(task, old)
    with pytest.raises(LeaseLost):
        await ledger.close(task, "done", {"a": 1}, old)
    with pytest.raises(LeaseLost):
        await ledger.finish(task, "done", {"a": 1}, {"from_agent": ledger.agent_id, "body": "x"}, old)
    with pytest.raises(LeaseLost):
        await ledger.begin_call(session, task, "write", effect=True, run=old)
    with pytest.raises(LeaseLost):
        await ledger.end_call(call, {"output": "late"}, old)
    await ledger.release(task, old)  # a stale release changes nothing
    assert (await db.select("tasks", id=task))[0]["state"] == "running"
    await ledger.mark_unknown([call], new)
    (row,) = await db.select("tool_calls", id=call)
    assert row["outcome"] == {"state": "outcome_unknown"} and row["finished_at"]
    await ledger.close(task, "done", {"a": 1}, new)


async def test_unfenced_call_shapes_are_removed(db, ledger):
    """Only the run-fenced functions remain exposed through PostgREST."""
    old, new = await open_one(ledger, "old shape"), await open_one(ledger, "new shape")
    with pytest.raises(APIError) as error:
        await db.rpc("task_close", p_id=old, p_state="done", p_result={"a": 1})
    assert error.value.code == "PGRST202"
    await ledger.close(new, "done", {"a": 1}, await _claim(ledger, new))
    assert [(await db.select("tasks", id=t))[0]["state"] for t in (old, new)] == ["open", "done"]
    message = {"from_agent": ledger.agent_id, "to_agent": ledger.agent_id, "body": "x"}
    with pytest.raises(APIError) as error:
        await db.rpc("task_finish", p_id=old, p_state="done", p_result={"a": 1}, p_message=message)
    assert error.value.code == "PGRST202"
    with pytest.raises(APIError, match="no route"):
        await ledger.finish(old, "done", {"a": 1}, message, str(uuid.uuid4()))
