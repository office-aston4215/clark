"""The memory process's pass against the real tables (marker db), with a fake embedder and a fake model chain. The
tests need a stack without pending memories: a pass would embed and extract those too, with fakes."""

import asyncio
import json
import re
import zlib
from datetime import UTC, datetime, timedelta

import pytest

from clark.common.testing import made_since
from clark.memory import models
from clark.memory.worker.extract import EXTRACT_WINDOW_CHUNKS
from clark.memory.worker.passes import Memory
from clark.providers.base import LimitError, ModelChain, TextDelta

pytestmark = pytest.mark.db

EMPTY = {"entities": [], "relations": [], "judgments": []}


def vector(text: str) -> list[float]:
    """Along component 1000 (far from any real bge-m3 vector), a little apart per text."""
    out = [0.0] * 1024
    out[999] = 1.0
    out[zlib.crc32(text.encode()) % 999] = 0.05
    return out


class FakeProvider:
    def __init__(self, answer):
        self.answer = answer

    async def stream(self, system, transcript, tools, events):
        prompt = transcript[-1]["content"]["text"]
        yield TextDelta(self.answer(re.search(r"The memory to extract:\nMemory (\S+) ", prompt).group(1)))


@pytest.fixture
async def memory(db, monkeypatch):
    left = "another test left memories pending on this stack"
    assert not await db.select("memories", is_null=("embedding",), columns="id"), left
    assert not await db.select("memories", is_null=("extracted_at", "document_id"), columns="id"), left
    # core_error would skip the same report while this one waits
    assert not await reports(db, "-infinity"), "a killed run left a memory report on this stack: run with --reset"
    since = await made_since(db)
    monkeypatch.setattr(models, "require_embedder", lambda: None)  # the passes use fake vectors
    m = Memory(db)
    m.answer = lambda memory_id: json.dumps(EMPTY)  # a test sets its own

    async def passages(texts):
        return [vector(t) for t in texts]

    async def chain():
        return ModelChain({"provider": "local", "model": "m"}, lambda entry: FakeProvider(lambda i: m.answer(i)))

    monkeypatch.setattr(m, "passages", passages)
    monkeypatch.setattr(m, "chain", chain)
    m.written = []
    yield m
    for id_ in m.written:
        await db.rpc("memory_delete", p_id=id_)
    for e in await db.select("entities", gt={"created_at": since}):
        await db.delete("entities", id=e["id"])
    for msg in await db.select("messages", gt={"created_at": since}):  # the pass's reports
        await db.delete("tasks", origin_message_id=msg["id"])
        await db.delete("message_content", id=msg["id"])


async def run_once(m: Memory) -> bool:
    """One embedding pass, then one extraction pass (the process runs them as two loops); True when one failed
    without marking a row (missing models) or ended at the models' limit. A failed row is marked and waits."""
    embed_left = await m.embed_pass()
    return await m.extract_pass() or embed_left


async def write(db, m: Memory, content: str) -> str:
    id_ = (
        await db.rpc("memory_write", p={"content": content, "epistemic_status": "owner_statement", "writer": "owner"})
    )["id"]
    m.written.append(id_)
    return id_


async def row(db, id_: str) -> dict:
    return (await db.select("memories", id=id_))[0]


async def reports(db, since: str) -> list[dict]:
    core = await db.core()
    return [
        x
        for x in await db.select("messages", gt={"created_at": since}, kind="error", to_agent=core["id"])
        if x["body"].startswith("The memory process")
    ]


async def close_reports(db, since: str) -> None:
    """Core took each report and finished it: core_error reports the same error again only after that."""
    core = await db.core()
    for r in await reports(db, since):
        task = await db.insert("tasks", {"agent_id": core["id"], "title": "report", "origin_message_id": r["id"]})
        await db.update("tasks", {"state": "done", "result": {}}, id=task["id"])


async def test_backlog_after_restart(db, memory):
    ids = [await write(db, memory, f"T9 backlog probe {i}: Mina met Taeho in Busan.") for i in range(3)]
    memory.answer = lambda i: json.dumps(
        {
            "entities": [{"ref": "new:1", "name": f"T9 probe entity {i}", "type": "other"}],
            "relations": [],
            "judgments": [],
        }
    )
    assert await run_once(memory) is False
    for id_ in ids:
        r = await row(db, id_)
        assert r["embedding"] is not None and r["extracted_at"] is not None and r["extract_problem"] is None
    entities = await db.select("entities", in_={"name": [f"T9 probe entity {i}" for i in ids]})
    assert len(entities) == 3 and all(e["embedding"] is not None for e in entities)


async def test_extract_failure_reported_once_and_row_waits(db, memory):
    since = await made_since(db)
    first = await write(db, memory, "T9 failure probe one")
    asked = []
    memory.answer = lambda i: asked.append(i) or "not json"
    assert await run_once(memory) is False  # marked, so no backoff of the loop's own
    r = await row(db, first)
    assert r["extract_problem"].startswith("the answer is not JSON")
    assert (r["retry_tries"], r["claimed_by"]) == (1, None) and r["retry_at"] is not None
    for _ in range(2):
        assert await run_once(memory) is False
    assert asked == [first]  # the row waits out its backoff: no second model call
    assert len(await reports(db, since)) == 1
    body = (await reports(db, since))[0]["body"]
    assert "not JSON" in body and "failure probe" not in body  # the reason, never the memory's text

    assert await db.rpc("memory_retry", p_id=first) == 1
    memory.answer = lambda i: json.dumps(EMPTY)
    assert await run_once(memory) is False
    r = await row(db, first)
    assert r["extracted_at"] is not None and r["extract_problem"] is None
    assert (r["retry_tries"], r["retry_at"], r["claimed_by"]) == (0, None, None)

    await close_reports(db, since)  # core_error skips an error that still waits for Core
    await write(db, memory, "T9 failure probe two")
    memory.answer = lambda i: "not json"
    assert await run_once(memory) is False
    assert len(await reports(db, since)) == 2  # a new run of failures is reported again


async def test_one_failing_memory_among_successes_reported_once(db, memory):
    since = await made_since(db)
    stuck = await write(db, memory, "T9 stuck probe")
    failing = {stuck}
    memory.answer = lambda i: "not json" if i in failing else json.dumps(EMPTY)
    for n in range(3):  # every pass the stuck one (retried by the owner) fails while a new one succeeds
        await write(db, memory, f"T9 stuck probe neighbour {n}")
        await db.rpc("memory_retry", p_id=stuck)
        assert await run_once(memory) is False
    assert len(await reports(db, since)) == 1

    failing.clear()
    await db.rpc("memory_retry", p_id=stuck)
    assert await run_once(memory) is False
    await close_reports(db, since)
    failing.add(await write(db, memory, "T9 stuck probe later"))
    assert await run_once(memory) is False
    assert len(await reports(db, since)) == 2  # after a pass with no failure, a new failure reports again


async def test_exhausted_chain_ends_the_pass_without_marking_rows(db, memory, monkeypatch):
    """D-AA: the pass stops at the first exhausted chain and keeps its reset; the rows are not marked, the run is
    reported once."""
    since = await made_since(db)
    ids = [await write(db, memory, f"T9 limit probe {i}") for i in range(2)]
    reset = datetime.now(UTC) + timedelta(hours=1)
    calls = []

    class Limited:
        async def stream(self, system, transcript, tools, events):
            calls.append(1)
            raise LimitError(reset, "usage limit")
            yield  # an async generator

    async def chain():
        return ModelChain({"provider": "local", "model": "m"}, lambda entry: Limited())

    fine = memory.chain
    monkeypatch.setattr(memory, "chain", chain)
    for _ in range(2):
        assert await run_once(memory) is True
        assert memory.limited_until == reset
    assert len(calls) == 2  # one per pass: the second row never reached the chain
    for id_ in ids:
        r = await row(db, id_)
        assert r["extracted_at"] is None and r["extract_problem"] is None
    (report,) = await reports(db, since)
    assert "limited until" in report["body"] and "not before the models' limit resets" in report["body"]

    monkeypatch.setattr(memory, "chain", fine)  # the reset came
    assert await run_once(memory) is False
    assert memory.limited_until is None


async def test_no_usable_key_report_names_the_key_check_not_a_limit(db, memory, monkeypatch):
    since = await made_since(db)
    await write(db, memory, "T9 no key probe")

    class NoKeys:
        async def usable(self, provider):
            return []

    async def chain():
        return ModelChain({"provider": "anthropic", "model": "m"}, lambda entry: None, keys=NoKeys())

    monkeypatch.setattr(memory, "chain", chain)
    assert await run_once(memory) is True
    (report,) = await reports(db, since)
    assert "No usable anthropic key" in report["body"] and "checks the keys again" in report["body"]
    assert "limit resets" not in report["body"]


async def test_limits_pause_and_failing_row_are_reported_apart(db, memory, monkeypatch):
    """D-R, one report per source: a row that keeps failing does not hide the models' limit, nor the other way."""
    since = await made_since(db)
    apart = await write(db, memory, "T9 limit apart probe")
    memory.answer = lambda i: "not json"
    assert await run_once(memory) is False
    fine = memory.chain

    class Limited:
        async def stream(self, system, transcript, tools, events):
            raise LimitError(datetime.now(UTC) + timedelta(hours=1), "usage limit")
            yield  # an async generator

    async def limited():
        return ModelChain({"provider": "local", "model": "m"}, lambda entry: Limited())

    monkeypatch.setattr(memory, "chain", limited)
    await db.rpc("memory_retry", p_id=apart)  # the owner asks for the failed row again; the limit stops it
    for _ in range(2):
        assert await run_once(memory) is True
    bodies = [r["body"] for r in await reports(db, since)]
    assert len(bodies) == 2 and sorted("limited until" in b for b in bodies) == [False, True]
    assert any("not JSON" in b for b in bodies)

    monkeypatch.setattr(memory, "chain", fine)  # the reset came; the row still fails: a new limits run reports again
    assert await run_once(memory) is False
    await db.rpc("memory_retry", p_id=apart)
    monkeypatch.setattr(memory, "chain", limited)
    assert await run_once(memory) is True
    assert len(await reports(db, since)) == 3


async def test_judgment_applied(db, memory):
    older = await write(db, memory, "T9 judgment probe: Mina lives in Busan.")
    newer = await write(db, memory, "T9 judgment probe: Mina moved to Daegu.")
    judged = {newer: [{"memory": older, "kind": "supersedes", "reason": "Mina moved."}]}
    memory.answer = lambda i: json.dumps({**EMPTY, "judgments": judged.get(i, [])})
    assert await run_once(memory) is False
    r = await row(db, older)
    assert (r["status"], r["superseded_by"]) == ("superseded", newer)
    assert (await row(db, newer))["status"] == "active"


async def test_one_bad_text_holds_back_only_its_row(db, memory, monkeypatch):
    since = await made_since(db)
    good = [await write(db, memory, f"T9 embed probe {i}") for i in range(2)]
    bad = await write(db, memory, "T9 embed probe BAD")
    fine = memory.passages

    async def passages(texts):
        if any("BAD" in t for t in texts):
            raise ValueError("the pipeline refuses this text")
        return await fine(texts)

    monkeypatch.setattr(memory, "passages", passages)
    assert await run_once(memory) is False
    for id_ in good:
        assert (await row(db, id_))["embedding"] is not None
    r = await row(db, bad)
    assert (r["embedding"], r["extract_problem"]) == (None, "embedding failed: ValueError")
    assert r["retry_tries"] == 1 and r["retry_at"] is not None
    (report,) = await reports(db, since)
    assert "ValueError" in report["body"] and "BAD" not in report["body"]
    assert "limit" not in report["body"]  # the models' limit is extraction's alone
    assert await run_once(memory) is False  # the row waits out its backoff
    assert (await row(db, bad))["retry_tries"] == 1
    await db.rpc("memory_retry", p_id=bad)
    assert await run_once(memory) is False
    assert (await row(db, bad))["retry_tries"] == 1  # tried again once more, after the reset to 0
    assert len(await reports(db, since)) == 1  # one report per run of failures
    monkeypatch.setattr(memory, "passages", fine)
    await db.rpc("memory_retry", p_id=bad)
    assert await run_once(memory) is False
    r = await row(db, bad)
    assert r["embedding"] is not None and r["extract_problem"] is None


async def test_a_long_documents_sections_are_stored_as_one_in_order(db, memory, monkeypatch):
    """Two sections are read at a time. The later one answers first and states the same fact: what is stored is what
    reading them one after another stores."""
    chunks = [{"seq": i, "content": f"T9 section chunk {i}"} for i in range(2 * EXTRACT_WINDOW_CHUNKS + 1)]
    doc = await db.rpc(
        "memory_write",
        p={
            "writer": "owner",
            "epistemic_status": "external_info",
            "document": {"title": "T9 sections probe", "chunks": chunks},
        },
    )
    memory.written.append(doc["id"])
    running = most = 0

    class Sections:
        async def stream(self, system, transcript, tools, events):
            nonlocal running, most
            n = int(re.search(r"Part (\d) of 3", transcript[-1]["content"]["text"]).group(1))
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.3 / n)
            running -= 1
            yield TextDelta(
                json.dumps(
                    {
                        "description": f"T9 part {n}.",
                        "relations": [],
                        "episodes": [{"content": "T9 the same fact"}, {"content": f"T9 fact {n}"}],
                        "entities": [{"ref": "a", "name": "T9 sections entity", "type": "project"}],
                        "links": [{"episode": 1, "ref": "a"}],
                    }
                )
            )

    async def chain():
        return ModelChain({"provider": "local", "model": "m"}, lambda entry: Sections())

    monkeypatch.setattr(memory, "chain", chain)
    assert await run_once(memory) is False
    assert most == 2
    (d,) = await db.select("documents", id=doc["id"])
    assert d["extracted_at"] is not None and d["description"] == "T9 part 1."
    facts = [m["content"] for m in await db.select("memories", derived_from=doc["id"], columns="content")]
    assert sorted(facts) == ["T9 fact 1", "T9 fact 2", "T9 fact 3", "T9 part 1.", *["T9 the same fact"] * 3]
    assert len(await db.select("entities", name="T9 sections entity")) == 1


async def test_waits_until_conversation_closes():
    m = Memory(None)
    m.voice_open.set()
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            m.voice_open.clear()

    await m.wait_voice(sleep=sleep)
    assert len(sleeps) == 3


async def test_no_conversation_no_wait():
    async def sleep(seconds):
        pytest.fail("slept without an open conversation")

    await Memory(None).wait_voice(sleep=sleep)
