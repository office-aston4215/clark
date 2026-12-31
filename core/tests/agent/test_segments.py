import asyncio
import contextlib
import functools
import itertools
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from ledger_helpers import Stamped, open_one

from clark.agent import segments
from clark.agent.ledger import Ledger
from clark.agent.run.scheduler import Executor
from clark.agent.run.task_run import NO_RESULT_NOTE
from clark.agent.tools import tools_for
from clark.providers import claude_sdk
from clark.providers.base import (
    ChainExhausted,
    ContextFull,
    TextDelta,
    TurnEnd,
    Usage,
    run_tool,
)
from clark.providers.factory import default_factory

WAIT = 45  # seconds; above live.SAFETY_READ_SECONDS
# no bundle: the transcripts the tests compare hold only what they put in
NO_MEMORY = {"permissions": {"memory": "none"}}


def answer(text):
    async def turn(transcript, tools, events):
        yield TextDelta(text)
        yield TurnEnd()

    return turn


def closes(result):
    async def turn(transcript, tools, events):
        await run_tool(tools, events, "p1", "task_done", {"result": result})
        yield TurnEnd()

    return turn


async def full(transcript, tools, events):
    raise ContextFull("the prompt is too long")
    yield  # a generator


def near_window(tokens):
    """A turn whose last call read `tokens` of prompt, then answers without closing the task."""

    async def turn(transcript, tools, events):
        await events.usage("fake", "m", Usage(tokens, 1, 0, 0))
        yield TextDelta("working")
        yield TurnEnd()

    return turn


class FakeChain:
    """One scripted turn per stream() call (then plain answers). `calls` holds each request's transcript and tools;
    `log` the order of streams and closes, per session (the executor's own session is number 1)."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls: list[list[dict]] = []
        self.tool_lists: list[list] = []
        self.log: list[tuple[str, int]] = []
        self.pair = {"provider": "local", "model": "m"}  # a test gives "m" a window in segments.CONTEXT_WINDOWS
        self.made = 0

    def session(self, on_switch=None):
        self.made += 1
        return _Session(self, self.made)


class _Session:
    def __init__(self, chain, n):
        self.chain, self.n = chain, n

    async def aclose(self):
        self.chain.log.append(("aclose", self.n))

    async def stream(self, system, transcript, tools, events):
        chain = self.chain
        chain.calls.append(transcript)
        chain.tool_lists.append(tools)
        chain.log.append(("stream", self.n))
        turn = chain.turns.pop(0) if chain.turns else answer("ok")
        async for d in turn(transcript, tools, events):
            yield d


@pytest.fixture
async def agents(db):
    made = []

    async def make(**cols):
        slug = f"t-seg-{uuid.uuid4().hex[:8]}"
        row = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False, **NO_MEMORY, **cols})
        made.append(row["id"])
        return row

    yield make
    for agent_id in made:
        await db.delete("agents", id=agent_id)  # cascades to messages, tasks, sessions, segments, items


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


async def history_task(db, agent, turns=6):
    """A task with its session already holding `turns` completed turns and the message that opened the task."""
    msg = await db.insert("messages", {"to_agent": agent["id"], "body": "do it"})
    ledger = Ledger(db, agent["id"])
    task = await open_one(ledger, "do it", origin_message_id=msg["id"])
    session = await db.insert(
        "sessions", {"agent_id": agent["id"], "task_id": task, "provider": "fake", "model": "m", "state": "open"}
    )
    for n in range(1, turns + 1):
        await ledger.append(session["id"], "user", {"text": f"q{n}"})
        await ledger.append(session["id"], "assistant", {"text": f"a{n}"})
    await ledger.append(session["id"], "user", {"text": "Message from the owner:\ndo it", "message_id": msg["id"]})
    return msg, task, session


async def closed(db, message_id):
    rows = await db.select("tasks", origin_message_id=message_id)
    return rows[0] if rows and rows[0]["state"] in ("done", "failed") else None


def texts(items):
    return [i["content"]["text"] for i in items if "text" in i["content"]]  # a closed task's last tool call has none


def executor(db, agent, chain):
    return Executor(db, agent, chain, Ledger(db, agent["id"]), functools.partial(tools_for, agent))


async def segment_items(db, session, seq):
    return await db.rpc_rows("segment_items", p_session=session["id"], p_seq=seq)


# --- the segment replaces itself


@pytest.mark.db
async def test_context_full_replaces_and_retries(db, agents):
    """A provider that refuses the prompt's size no longer fails the run for ever."""
    agent = await agents()
    msg, _, session = await history_task(db, agent, turns=2)
    chain = FakeChain(full, answer("The summary."), closes("done"))
    async with running(executor(db, agent, chain)):
        done = await until(lambda: closed(db, msg["id"]))
    assert done["state"] == "done" and done["result"] == {"result": "done"}
    segs = await db.select("session_segments", order="seq", session_id=session["id"])
    assert [(s["seq"], s["summary"]) for s in segs] == [(0, None), (1, "The summary.")]
    old = await segment_items(db, session, 0)
    assert texts(old)[:4] == ["q1", "a1", "q2", "a2"]  # nothing was deleted
    new = await segment_items(db, session, 1)
    assert texts(new)[0] == "q1" and "do it" in texts(new)[4]  # the turns and the pending input were carried
    retry = chain.calls[2]
    assert retry[0]["content"]["cache"] is True and "The summary." in retry[0]["content"]["text"]
    assert chain.tool_lists[1] == []  # the summary request has no tools
    assert chain.calls[1][-1]["content"]["text"] == segments.SUMMARY_PROMPT


@pytest.mark.db
async def test_near_window_replaces_after_turn(db, agents, monkeypatch):
    agent = await agents()
    msg, _, _ = await history_task(db, agent, turns=6)
    monkeypatch.setitem(segments.CONTEXT_WINDOWS, "m", 1000)
    chain = FakeChain(near_window(850), answer("The summary."), closes("fine"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    assert len(chain.calls) == 3  # the turn, the summary, the reminder turn on the new segment
    assert chain.calls[1][-1]["content"]["text"] == segments.SUMMARY_PROMPT
    third = chain.calls[2]
    assert third[0]["content"]["cache"] is True and "The summary." in third[0]["content"]["text"]
    # the last four turns
    assert [i["content"]["text"] for i in third[1:-1]] == [
        Stamped("q4"),
        "a4",
        Stamped("q5"),
        "a5",
        Stamped("q6"),
        "a6",
        Stamped("Message from the owner:\ndo it"),
        "working",
    ]
    assert third[-1]["content"]["text"] == Stamped(NO_RESULT_NOTE)


@pytest.mark.db
async def test_keep_fewer_turns_when_still_full(db, agents):
    """Review Focus 3, F12: a new segment the provider refuses too is replaced again with 3, 2, 1, 0 turns; the turn in
    progress is always carried, so keep 0 still carries the pending input."""
    agent = await agents()
    msg, _, session = await history_task(db, agent, turns=6)
    chain = FakeChain(
        full, answer("S1"), full, answer("S2"), full, answer("S3"), full, answer("S4"), full, answer("S5"), closes("ok")
    )
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    pending = "Message from the owner:\ndo it"
    assert texts(await segment_items(db, session, 1)) == ["q3", "a3", "q4", "a4", "q5", "a5", "q6", "a6", pending]
    assert texts(await segment_items(db, session, 2)) == ["q4", "a4", "q5", "a5", "q6", "a6", pending]
    assert texts(await segment_items(db, session, 3)) == ["q5", "a5", "q6", "a6", pending]
    assert texts(await segment_items(db, session, 4)) == ["q6", "a6", pending]
    assert texts(await segment_items(db, session, 5)) == [pending]


@pytest.mark.db
async def test_context_full_with_nothing_left_to_drop_fails_the_run(db, agents):
    agent = await agents()
    _, task, _ = await history_task(db, agent, turns=0)
    chain = FakeChain(*([full, answer("S")] * 5), full)
    async with running(executor(db, agent, chain)):
        (report,) = await until(lambda: db.select("messages", kind="error", from_agent=agent["id"]))
    assert "ContextFull" in report["body"] and "stays open" in report["body"]  # the run failed, not the task
    assert (await db.select("tasks", id=task))[0]["state"] not in ("done", "failed")


@pytest.mark.db
async def test_new_segment_reconnects_sdk(db, agents):
    """A new segment ends the conversation's chain session, so claude_sdk connects again with the segment's replay."""
    agent = await agents()
    msg, _, _ = await history_task(db, agent, turns=2)
    chain = FakeChain(full, answer("S"), closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    log = chain.log[:5]
    assert log == [("stream", 1), ("stream", 2), ("aclose", 2), ("aclose", 1), ("stream", 1)]
    # the summary's own session is closed, then the conversation's, before the retry streams


# --- replay and its cuts


def test_replay_leads_with_cached_bundle_and_summary():
    segment = {"seq": 1, "summary": "earlier", "bundle": "memory text"}
    items = [{"id": 5, "role": "user", "content": {"text": "hi"}}]
    out = segments.replay(segment, items, None)
    assert out[0] == {"role": "system", "content": {"text": "memory text", "cache": True}}
    assert out[1]["role"] == "system" and out[1]["content"]["cache"] is True and "earlier" in out[1]["content"]["text"]
    assert out[2:] == [{"role": "user", "content": {"text": "hi"}}]
    assert segments.replay({"seq": 0, "summary": None, "bundle": None}, items, None) == out[2:]


def test_replay_stamps_input_items_from_their_stored_time():
    """An input item is led by the time it was stored, in the owner's zone; the same items replay the same (caches)."""
    at = "2026-12-19T05:03:59.5+00:00"
    items = [
        {"id": 1, "role": "user", "content": {"text": "hi"}, "created_at": at},
        {"id": 2, "role": "assistant", "content": {"text": "hello"}, "created_at": at},
        {"id": 3, "role": "tool_result", "content": {"id": "c1", "output": "x"}, "created_at": at},
        {"id": 4, "role": "system", "content": {"text": "note"}, "created_at": at},
    ]
    segment = {"seq": 0, "summary": None, "bundle": None}
    out = segments.replay(segment, items, None, "Asia/Seoul")
    assert out[0]["content"]["text"] == "[2026-12-19 Sat 14:03 Asia/Seoul]\nhi"
    assert out[3]["content"]["text"] == "[2026-12-19 Sat 14:03 Asia/Seoul]\nnote"
    assert [o["content"] for o in out[1:3]] == [i["content"] for i in items[1:3]]
    assert segments.replay(segment, items, None, "Asia/Seoul") == out
    assert items[0]["content"]["text"] == "hi"  # the stored item is not changed
    assert segments.replay(segment, items, None) == [{"role": i["role"], "content": i["content"]} for i in items]


def test_oversized_item_cut_with_note():
    """Plan ruling 3: an item bigger than the window is replayed cut to fit, with a note naming its stored id."""
    big = {"id": 77, "role": "tool_result", "content": {"id": "c1", "output": "x" * 5000}}
    small = {"id": 78, "role": "user", "content": {"text": "ok"}}
    out = segments.replay({"seq": 0, "summary": None, "bundle": None}, [big, small], 1000)
    cut = out[0]["content"]["output"]
    assert len(cut) < 1000 and cut.startswith("x" * 100) and "transcript item 77" in cut
    assert out[1] == {"role": "user", "content": {"text": "ok"}}
    assert len(big["content"]["output"]) == 5000  # the stored item is whole


def test_turns_group_consecutive_inputs():
    items = [{"role": r, "content": {}} for r in ("system", "user", "assistant", "tool_call", "tool_result", "user")]
    assert [len(t) for t in segments.turns(items)] == [5, 1]  # a run of inputs starts one turn


def test_window_takes_the_longest_known_prefix(monkeypatch):
    monkeypatch.setattr(
        segments, "CONTEXT_WINDOWS", {"claude-": 200_000, "claude-opus-5": 1_000_000, "gemini-": 1_048_576}
    )
    assert segments.window({"model": "claude-opus-5-5"}) == 1_000_000  # the longest prefix wins
    assert segments.window({"model": "claude-haiku-4-5"}) == 200_000
    assert segments.window({"model": "gemini-3"}) == 1_048_576
    assert segments.window({"model": "llama-local"}) is None  # unknown: replaced only on ContextFull


class SummaryDb:
    """What `segments.replace` needs of a database, over fakes: it records the replacement."""

    def __init__(self):
        self.replaced = []

    async def setting(self, key):
        return {"facts": 1, "episodes": 1, "days": 7, "entities": 1, "contradictions": 1}

    async def rpc(self, name, **args):
        if name == "memory_bundle":
            return {"facts": []}
        self.replaced.append(args)
        return {"seq": 1, "summary": args["p_summary"], "bundle": args["p_bundle"]}


async def test_summary_request_cuts_and_drops_oldest_turns(monkeypatch):
    """F5: the summary request replays with the same cut as `replay` and drops the oldest turns first: here the
    segment alone is three times the window, and one item is bigger than the window."""
    monkeypatch.setitem(segments.CONTEXT_WINDOWS, "m", 500)  # 500 tokens: CHARS_PER_TOKEN of them in characters
    chain = FakeChain(answer("S"))
    wchars = 500 * segments.CHARS_PER_TOKEN
    items, n = [], itertools.count(1)
    for t in range(1, 11):
        items.append({"id": next(n), "role": "user", "content": {"text": f"q{t} " + "u" * (wchars // 3)}})
        items.append({"id": next(n), "role": "assistant", "content": {"text": f"a{t}"}})
    items.append({"id": next(n), "role": "tool_result", "content": {"id": "c", "output": "y" * (3 * wchars)}})
    assert sum(len(i["content"].get("text") or i["content"].get("output")) for i in items) > 3 * wchars
    db = SummaryDb()
    segment = {"seq": 0, "summary": None, "bundle": None}
    new = await segments.replace(db, chain, "s1", segment, items, "system", {"permissions": {"memory": "none"}}, keep=2)
    (request,) = chain.calls
    asked = [i["content"].get("text", "") for i in request]
    assert not any(t.startswith(f"q{k} ") for t in asked for k in range(1, 6))  # the oldest turns went first
    assert any(t.startswith("q10 ") for t in asked)  # the newest stayed
    # the big item, cut with its note
    assert any("transcript item" in (i["content"].get("output") or "") for i in request)
    assert asked[-1] == segments.SUMMARY_PROMPT
    assert new == {"seq": 1, "summary": "S", "bundle": None}
    (call,) = db.replaced
    assert call["p_copy"] == [i["id"] for i in items[14:]]  # the last two turns and the one in progress


# --- the memory bundle


async def test_bundle_absent_without_memory_read():
    for level in ("none", "bogus"):
        assert await segments.bundle_text(None, {"permissions": {"memory": level}}) is None
    db = SummaryDb()
    for row in ({"permissions": {"memory": "read"}}, {}):  # absent: write
        text = await segments.bundle_text(db, row)
        assert text and "outside Clark (memory)" in text


# --- Core reads only the new items


class CoreDb:
    """The Db calls Core's executor makes, over dicts, with `gt`."""

    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.ids = itertools.count(1)
        self.reads: list[dict] = []

    async def select(self, table, *, order=None, gt=None, is_null=(), in_=None, **eq):
        if table == "transcript_items":
            self.reads.append({"gt": gt, **eq})
        rows = [
            dict(r)
            for r in self.tables.get(table, [])
            if all(r.get(k) == v for k, v in eq.items())
            and all(r.get(k) is None for k in is_null)
            and all(r[k] > v for k, v in (gt or {}).items())
        ]
        return sorted(rows, key=lambda r: r[order]) if order else rows

    async def insert(self, table, row):
        n = next(self.ids)
        row = {
            "id": n if table == "transcript_items" else str(uuid.uuid4()),
            "created_at": f"2026-12-19T00:00:00.{n:06}+00:00",
            **row,
        }
        if table == "transcript_items":
            row["segment"] = 0
        if table == "messages":
            row = {"label": None, "cut": False, "to_agent": None, **row}
        self.tables.setdefault(table, []).append(row)
        return dict(row)

    async def update(self, table, values, **eq):
        return []

    async def rpc(self, name, **args):
        return True if name in ("tasks_claim", "task_beat") else []

    async def rpc_rows(self, name, **args):
        assert name == "segment_items"
        return await self.select("transcript_items", session_id=args["p_session"], segment=args["p_seq"], order="id")

    async def setting(self, key):
        return None if key == "schedules.default_timezone" else 100  # no stamps: the exact replayed text is asserted


async def test_core_reads_only_new_items():
    db = CoreDb()
    row = {"id": "c1", "slug": "core", "human_channel": True, **NO_MEMORY}
    message = await db.insert("messages", {"from_agent": None, "body": "hello", "thread_id": "th", "kind": "message"})
    task = {"id": "t1", "title": "hello", "origin_message_id": message["id"], "origin_event_id": None, "restarts": 0}
    chain = FakeChain(answer("no marker"), answer("[Report] Done."))
    ex = Executor(db, row, chain, Ledger(db, "c1"), lambda _: [])
    await ex._run_work([task], ex.core_run.conv)
    reads = [r for r in db.reads if r.get("session_id") and "columns" not in r]  # not _held_in_session's lookup
    prepared = [i["id"] for i in db.tables["transcript_items"] if i["role"] in ("system", "user")][:2]
    assert len(reads) == 2 and reads[0]["gt"] is None  # the run's one whole read, then the new items only
    assert reads[1]["gt"] == {"id": prepared[-1]}
    assert len(chain.calls) == 2 and chain.calls[1][-1]["content"]["text"].startswith("Your answer had no")
    assert [i["content"]["text"] for i in chain.calls[1][:-1]] == [i["content"]["text"] for i in chain.calls[0]] + [
        "no marker"
    ]


# --- claude_sdk's CLI settings


async def test_sdk_env_compact_off_and_core_1h(monkeypatch, tmp_path):
    from clark.providers import base

    seen = {}

    class FakeClient:
        def __init__(self, options):
            seen.clear()
            seen.update(options.env)

        async def connect(self):
            pass

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", FakeClient)
    monkeypatch.setattr(base, "secret", lambda name: "value")
    entry = {"provider": "anthropic", "model": "m", "credential": "tok", "auth": "oauth"}
    await default_factory(entry, workspace=str(tmp_path))._connect("", [])
    assert seen["DISABLE_AUTO_COMPACT"] == "1" and "ENABLE_PROMPT_CACHING_1H" not in seen
    await default_factory(entry, workspace=str(tmp_path), core=True)._connect("", [])
    assert seen["DISABLE_AUTO_COMPACT"] == "1" and seen["ENABLE_PROMPT_CACHING_1H"] == "1"


# --- ContextFull per adapter


async def test_adapters_raise_context_full(monkeypatch):
    import httpx
    import openai
    from google.genai import errors

    from clark.providers import gemini, openai_api

    request = httpx.Request("POST", "http://x")

    # OpenAI: 400 with code context_length_exceeded
    body = {
        "error": {
            "message": "This model's maximum context length is 400000 tokens.",
            "type": "invalid_request_error",
            "code": "context_length_exceeded",
        }
    }
    too_big = openai.BadRequestError("m", response=httpx.Response(400, request=request, json=body), body=body["error"])

    async def create(**kwargs):
        raise too_big

    openai_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(openai_api.openai, "AsyncOpenAI", lambda **kw: openai_client)
    monkeypatch.setattr(openai_api, "secret_or_limit", lambda credential: "key")
    with pytest.raises(ContextFull):
        [
            d
            async for d in openai_api.OpenAiProvider("m", "k", None).stream(
                "s", [], [], SimpleNamespace(progress=lambda: None)
            )
        ]

    # Gemini: 400 INVALID_ARGUMENT, "The input token count exceeds the maximum number of tokens allowed"
    over = errors.ClientError(
        400,
        {
            "error": {
                "code": 400,
                "status": "INVALID_ARGUMENT",
                "message": "The input token count (1100000) exceeds the maximum number of tokens allowed (1048576).",
            }
        },
    )

    async def generate(**kwargs):
        raise over

    monkeypatch.setattr(gemini, "secret_or_limit", lambda credential: "key")
    provider = gemini.GeminiProvider("m", "k")
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate)))
    provider._key = "key"
    with pytest.raises(ContextFull):
        [d async for d in provider.stream("s", [], [], SimpleNamespace(progress=lambda: None))]


async def test_claude_sdk_prompt_too_long_is_context_full():
    """The CLI answers an oversized prompt with an assistant message of the error kind `invalid_request` whose whole
    text is `Prompt is too long`."""
    from claude_agent_sdk import AssistantMessage, TextBlock

    class Client:
        async def query(self, prompt):
            pass

        async def disconnect(self):
            pass

        async def receive_response(self):
            yield AssistantMessage([TextBlock("Prompt is too long")], "m", error="invalid_request")

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = Client()
    events = SimpleNamespace(progress=lambda: None)
    with pytest.raises(ContextFull):
        [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], events)]
    assert provider._client is None  # the failed turn's client is dropped


# --- review fixes


def test_carried_always_holds_the_origin_of_an_open_task():
    """I2: the turn naming an open task's origin message or event goes along, whole, even when `keep` drops it."""
    items = []
    for n in range(1, 6):
        origin = {"message_id": "m1"} if n == 1 else {"event_id": "e3"} if n == 3 else {}
        items.append({"id": 2 * n - 1, "role": "user", "content": {"text": f"q{n}", **origin}})
        items.append({"id": 2 * n, "role": "assistant", "content": {"text": f"a{n}"}})
    ids = lambda *pin: [i["id"] for i in segments.carried(items, 1, set(pin))]
    assert ids() == [9, 10]
    assert ids("m1") == [1, 2, 9, 10]
    assert ids("m1", "e3") == [1, 2, 5, 6, 9, 10]
    assert [i["id"] for i in segments.carried(items, 0, {"m1"})] == [1, 2]


@pytest.mark.db
async def test_replace_keeps_the_origin_turn_of_the_open_task(db, agents):
    agent = await agents()
    msg, _, session = await history_task(db, agent, turns=0)
    ledger = Ledger(db, agent["id"])
    await ledger.append(session["id"], "assistant", {"text": "early answer"})  # the origin turn is completed
    for n in range(2, 8):
        await ledger.append(session["id"], "user", {"text": f"q{n}"})
        await ledger.append(session["id"], "assistant", {"text": f"a{n}"})
    chain = FakeChain(full, answer("S"), closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    new = await segment_items(db, session, 1)
    # the origin message is in the new segment, so `_prepare` never adds it a second time
    assert [i["content"]["text"] for i in new if i["content"].get("message_id") == msg["id"]] == [
        "Message from the owner:\ndo it"
    ]


# --- final review fixes


def raises(exc):
    async def turn(transcript, tools, events):
        raise exc
        yield  # a generator

    return turn


@pytest.mark.db
@pytest.mark.parametrize("failure", [ChainExhausted(datetime.now(UTC)), RuntimeError("the model did not finish")])
async def test_failed_replace_after_a_finished_turn_does_not_run_another_turn(db, agents, failure, monkeypatch):
    """I1: the answer was delivered; a summary that fails is retried at a later turn's end, never a new answer."""
    agent = await agents()
    msg, _, _ = await history_task(db, agent, turns=6)
    monkeypatch.setitem(segments.CONTEXT_WINDOWS, "m", 1000)
    chain = FakeChain(near_window(850), raises(failure), closes("fine"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    assert len(chain.calls) == 3  # the turn, the failed summary, then only Clark's own reminder
    assert chain.calls[2][-1]["content"]["text"] == Stamped(NO_RESULT_NOTE)


@pytest.mark.db
async def test_summary_stream_counts_as_progress(db, agents, monkeypatch):
    """I2: the stall sweep must not take a task whose summary is being written."""
    agent = await agents()
    msg, task, _ = await history_task(db, agent, turns=6)
    moved = []

    async def summary(transcript, tools, events):
        before = ex._progress[task]
        await asyncio.sleep(0.01)
        events.progress()
        moved.append(ex._progress[task] > before)
        yield TextDelta("S")
        yield TurnEnd()

    monkeypatch.setitem(segments.CONTEXT_WINDOWS, "m", 1000)
    chain = FakeChain(near_window(850), summary, closes("fine"))
    ex = executor(db, agent, chain)
    async with running(ex):
        await until(lambda: closed(db, msg["id"]))
    assert moved == [True]


def test_carried_holds_the_subtask_items_of_the_run():
    """I3: an item naming a subtask of the run goes along, so `_subtask_notes` does not add it again."""
    items = []
    for n in range(1, 6):
        extra = {"subtask_of": "t1"} if n == 1 else {"subtask_id": "c2"} if n == 3 else {}
        items.append({"id": 2 * n - 1, "role": "user", "content": {"text": f"q{n}", **extra}})
        items.append({"id": 2 * n, "role": "assistant", "content": {"text": f"a{n}"}})
    assert [i["id"] for i in segments.carried(items, 1, {"t1", "c2"})] == [1, 2, 5, 6, 9, 10]


@pytest.mark.db
async def test_replace_keeps_the_closed_child_item_of_a_parent(db, agents):
    agent = await agents()
    msg, task, session = await history_task(db, agent, turns=0)
    ledger = Ledger(db, agent["id"])
    await ledger.append(session["id"], "assistant", {"text": "early answer"})  # the origin turn is completed
    child = (
        await db.insert(
            "tasks",
            {
                "agent_id": agent["id"],
                "title": "kid",
                "parent_id": task,
                "state": "done",
                "result": {"result": "kid result"},
            },
        )
    )["id"]
    await ledger.append(session["id"], "user", {"text": "Subtask kid done: kid result", "subtask_id": child})
    await ledger.append(session["id"], "assistant", {"text": "noted"})
    for n in range(2, 8):
        await ledger.append(session["id"], "user", {"text": f"q{n}"})
        await ledger.append(session["id"], "assistant", {"text": f"a{n}"})
    chain = FakeChain(full, answer("S"), closes("ok"))
    async with running(executor(db, agent, chain)):
        await until(lambda: closed(db, msg["id"]))
    new = await segment_items(db, session, 1)
    assert [t for t in texts(new) if t.startswith("Subtask kid")] == ["Subtask kid done: kid result"]


@pytest.mark.db
async def test_bundle_shows_ids(db):
    """A conflict in the bundle names both memories by id, so Core can resolve the pair."""
    rows = [
        await db.rpc(
            "memory_write", p={"content": f"bundle ids probe {i}", "epistemic_status": "inference", "writer": "owner"}
        )
        for i in range(2)
    ]
    try:
        await db.insert(
            "contradictions",
            {"memory_a": rows[0]["id"], "memory_b": rows[1]["id"], "kind": "conflict", "reason": "bundle ids probe"},
        )
        text = await segments.bundle_text(db, {})
        assert text and rows[0]["id"] in text and rows[1]["id"] in text
    finally:
        for row in rows:
            await db.delete("memory_content", id=row["id"])
