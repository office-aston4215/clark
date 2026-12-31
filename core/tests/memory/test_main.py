"""The memory process's two loops (no database): embedding never waits for extraction, an exhausted model chain holds
extraction back until its reset (D-AA), and a loop sleeps until the next retry or a wake, never forever."""

import asyncio
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from clark.kernel import compute
from clark.memory import models
from clark.memory.server import app as server
from clark.memory.server import loopback
from clark.memory.worker import ingest, ingest_drive
from clark.memory.worker import passes as memory_main
from clark.providers.base import ChainExhausted

RealMemory = memory_main.Memory


class FakeMemory:
    def __init__(self, db):
        self.limited_until = None
        self.embeds = self.extracts = 0
        self.extracting = asyncio.Event()  # cleared by a test: the extraction pass waits for it
        self.extracting.set()
        self.limit = None  # seconds the next extraction pass finds the chain limited for
        self.voice_open, self.stopped = asyncio.Event(), asyncio.Event()
        self.next = None  # what memory_next_retry answers
        self.embed_left = False  # the embedding pass fails without marking rows
        self.embed_times: list[float] = []
        self.missing = False  # the embedding models are not there

    def progress(self, what):
        pass

    def done(self, what):
        pass

    async def next_retry(self):
        return self.next

    async def until_models(self, at):
        await asyncio.sleep((at - datetime.now(UTC)).total_seconds())

    async def blocked(self):
        return "models missing" if self.missing else None

    async def embed_pass(self) -> bool:
        self.embeds += 1
        self.embed_times.append(time.monotonic())
        return self.embed_left

    async def extract_pass(self) -> bool:
        self.extracts += 1
        self.limited_until = None
        await self.extracting.wait()
        if self.limit is not None:
            self.limited_until, self.limit = datetime.now(UTC) + timedelta(seconds=self.limit), None
            return True
        return False


async def until(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


@pytest.fixture
async def run(monkeypatch):
    inserts: asyncio.Queue = asyncio.Queue()
    updates: asyncio.Queue = asyncio.Queue()
    wake_ifs = {}
    made = []

    async def watch(db, table, agent_id, event, wake_if=None):
        wake_ifs[event] = wake_ifs[(table, event)] = wake_if
        queue = inserts if event == "INSERT" else updates
        while True:
            yield await queue.get()

    def memory(db):
        made.append(FakeMemory(db))
        return made[0]

    async def no_conversation(db, open_):
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_main, "watch", watch)
    monkeypatch.setattr(memory_main, "follow_conversation", no_conversation)

    async def no_stop(db, stopped):
        stopped.clear()
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_main, "follow_estop", no_stop, raising=False)
    monkeypatch.setattr(memory_main, "Memory", memory)

    async def no_ingest(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_main.ingest.Ingest, "run", no_ingest)
    monkeypatch.setattr(memory_main, "RETRY_FIRST_SECONDS", 0.1)
    monkeypatch.setattr(memory_main, "RETRY_MAX_SECONDS", 0.4)
    task = asyncio.create_task(memory_main.run(None, memory_main.Memory(None)))
    await until(lambda: made and made[0].extracts == 1)
    yield made[0], inserts, updates, wake_ifs
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_embedding_runs_while_an_extraction_is_stuck(run):
    memory, inserts, _, _ = run
    memory.extracting.clear()
    await inserts.put("insert")
    await until(lambda: memory.extracts == 2)  # the insert's extraction pass hangs on its model call
    await inserts.put("insert")
    await until(lambda: memory.embeds == 3)
    assert memory.extracts == 2
    memory.extracting.set()


async def test_an_exhausted_chain_waits_for_its_reset(run):
    memory, inserts, _, _ = run
    memory.limit = 0.6
    await inserts.put("insert")
    await until(lambda: memory.limited_until is not None)
    limited = datetime.now(UTC)
    await inserts.put("insert")
    await until(lambda: memory.embeds == 3)  # new memories are embedded meanwhile
    assert memory.extracts == 2
    await until(lambda: memory.extracts == 3)  # neither the inserts nor the 0.1 s retry ran it before the reset
    assert datetime.now(UTC) - limited >= timedelta(seconds=0.5)


async def test_loop_sleeps_until_next_retry(run):
    memory, inserts, _, _ = run
    memory.next = datetime.now(UTC) + timedelta(seconds=1.5)  # a row waits out its backoff
    await inserts.put("insert")  # one wake: the passes run once, then the loops wait for the retry
    await until(lambda: memory.embeds == 2)
    started = time.monotonic()
    await asyncio.sleep(0.4)
    assert memory.embeds == 2  # not woken by the 0.1 s backoff: nothing failed unmarked
    memory.next = None
    await until(lambda: memory.embeds == 3)
    assert time.monotonic() - started >= 1  # the retry time ended the sleep, not a poll


async def test_loop_with_nothing_waiting_sleeps_until_a_wake(run):
    memory, inserts, _, _ = run
    await asyncio.sleep(0.5)
    assert memory.embeds == 1  # no timer without a waiting row
    await inserts.put("insert")
    await until(lambda: memory.embeds == 2)


async def test_unmarked_failure_retries_with_backoff(run):
    memory, inserts, _, _ = run
    memory.embed_left = True  # the models are missing: nothing is marked, next_retry stays null
    await inserts.put("insert")
    await until(lambda: memory.embeds >= 7, timeout=8)
    gaps = [b - a for a, b in zip(memory.embed_times[1:], memory.embed_times[2:], strict=False)]
    assert gaps[0] >= 0.08 and gaps[1] >= 0.16 and gaps[2] >= 0.32  # 0.1, 0.2, 0.4 (a coarse Windows timer) ...
    assert gaps[4] < 1.5  # ... capped at RETRY_MAX_SECONDS: uncapped it would be 1.6
    memory.embed_left = False
    await until(lambda: memory.embeds >= 8, timeout=2)
    count = memory.embeds
    await asyncio.sleep(0.6)
    assert memory.embeds == count  # a clean pass ends the backoff


async def test_watch_wakes_do_not_cut_the_backoff_while_blocked(run, monkeypatch):
    memory, inserts, _, _ = run
    monkeypatch.setattr(memory_main, "RETRY_FIRST_SECONDS", 5)
    monkeypatch.setattr(memory_main, "RETRY_MAX_SECONDS", 5)
    memory.embed_left = memory.missing = True
    await inserts.put("insert")
    await until(lambda: memory.embeds == 2)
    for _ in range(4):  # the 30 s safety wakes and inserts of a blocked process
        await inserts.put("insert")
        await asyncio.sleep(0.05)
    assert memory.embeds == 2  # the cause (missing models) is unchanged: still waiting out the backoff
    memory.missing = memory.embed_left = False  # the models arrived
    await inserts.put("insert")
    await until(lambda: memory.embeds == 3, timeout=2)  # the change ends the wait before the 5 s


async def test_retry_update_wakes(run):
    memory, _, updates, wake_ifs = run
    retried = wake_ifs["UPDATE"]

    def update(**record) -> dict:
        return {
            "data": {
                "type": "UPDATE",
                "record": {"extract_problem": "x", "retry_at": None, "claimed_by": None, **record},
            }
        }

    assert retried(update())  # what memory_retry writes
    assert not retried(update(claimed_by="embed:1"))  # a claim
    assert not retried(update(retry_at="2026-12-13T10:00:00+00:00"))  # a failure's backoff
    assert not retried(update(extract_problem=None))  # a success or a vector

    def job(**record) -> dict:  # a memory_processing row
        return {"data": {"type": "UPDATE", "record": {"problem": "x", "retry_at": None, "claimed_by": None, **record}}}

    assert retried(job())  # what memory_retry writes
    assert not retried(job(claimed_by="embed:1"))  # a claim, and release's ended lease
    assert not retried(job(retry_at="2026-12-13T10:00:00+00:00"))  # memory_failed's backoff
    assert not retried(job(problem=None))  # memory_embedded, memory_apply_extraction
    before = memory.extracts
    await updates.put("update")
    await until(lambda: memory.extracts >= before + 1)  # and the embedding pass it wakes wakes it once more


async def test_a_failed_extraction_records_the_database_code(monkeypatch):
    """2026-12-27 16:01 left the row and the report reading only "APIError": a pool timeout and a refusal of
    `memory_apply_extraction` could not be told apart. The code comes along; the message, which may quote the
    memory, never does."""
    from postgrest.exceptions import APIError

    failed, reports = [], []

    async def core_error(db, text):
        reports.append(text)

    monkeypatch.setattr(memory_main, "core_error", core_error)

    class Db:
        async def rpc(self, name, **a):
            if name == "memory_context":
                raise APIError(
                    {
                        "code": "PGRST003",
                        "message": "Timed out acquiring connection from connection pool.",
                        "hint": None,
                        "details": None,
                    }
                )
            failed.append((name, a["p_problem"]))
            return True

    memory = RealMemory(Db())
    assert await memory.extract_one({"id": "m1", "_claim": "extract:1"}) is False
    assert failed == [("memory_failed", "APIError PGRST003")]
    assert len(reports) == 1 and "APIError PGRST003" in reports[0]
    assert "connection pool" not in failed[0][1] + reports[0]
    # An extractor refusal keeps its own words, and anything without a code keeps the bare class name.
    assert (
        memory_main.why_failed(memory_main.extract.ExtractError("the answer is not JSON")) == "the answer is not JSON"
    )
    assert memory_main.why_failed(ValueError("x")) == "ValueError"


async def test_an_extraction_cannot_replace_a_memory_written_after_it(monkeypatch):
    old = {
        "id": "00000000-0000-0000-0000-000000000001",
        "content": "Mina lives in Busan.",
        "writer": "owner",
        "epistemic_status": "owner_statement",
        "created_at": "2026-12-09T00:00:00+00:00",
    }
    new = {**old, "id": "00000000-0000-0000-0000-000000000002", "created_at": "2026-12-09T00:01:00+00:00"}
    applied = []

    class Db:
        async def rpc(self, name, **a):
            if name == "memory_context":
                return {"entities": [], "neighbours": [new]}
            applied.append((name, a["p"]["judgments"]))
            return None

    async def chain():
        return None

    async def run(chain, prompt):
        return {
            "category": "place",
            "entities": [],
            "relations": [],
            "judgments": [{"memory": new["id"], "kind": "supersedes", "reason": "moved"}],
        }

    memory = RealMemory(Db())
    monkeypatch.setattr(memory, "chain", chain)
    monkeypatch.setattr(memory_main.extract, "run", run)
    assert await memory.extract_one({**old, "_claim": "extract:1"}) is True
    assert applied == [("memory_apply_extraction", [{"memory": new["id"], "kind": "contradicts", "reason": "moved"}])]


class FakeDb:
    """The claim and write RPCs of one embedding pass."""

    def __init__(self, rows):
        self.todo, self.embedded, self.failed, self.calls, self.updates = rows, {}, [], [], []

    async def rpc(self, name, **a):
        self.calls.append((name, a))
        if name == "memory_claim_embed":
            page, self.todo = self.todo[: a["p_limit"]], self.todo[a["p_limit"] :]
            return page
        if name == "memory_embedded":
            self.embedded[a["p_id"]] = a["p_embedding"]
        elif name == "memory_failed":
            self.failed.append((a["p_id"], a["p_problem"]))
        return None

    async def update(self, table, values, **eq):
        self.updates.append((table, values, eq))
        return []


@pytest.fixture
def pipeline(monkeypatch):
    reports = []

    async def core_error(db, text):
        reports.append(text)

    monkeypatch.setattr(memory_main, "core_error", core_error)
    monkeypatch.setattr(models, "require_embedder", lambda: None)

    def make(rows, passages):
        memory = RealMemory(FakeDb(rows))

        async def fake_passages(texts):
            return passages(texts)

        monkeypatch.setattr(memory, "passages", fake_passages)
        return memory

    return make, reports


async def test_embed_pass_pages_until_short(pipeline, monkeypatch):
    make, _ = pipeline
    monkeypatch.setattr(memory_main, "PAGE", 3)
    memory = make([{"id": f"m{i}", "content": f"text {i}"} for i in range(7)], lambda texts: [[1.0]] * len(texts))
    assert await memory.embed_pass() is False
    claims = [a for n, a in memory.db.calls if n == "memory_claim_embed"]
    assert [c["p_limit"] for c in claims] == [3, 3, 3]  # pages of 3, 3 and 1: the short one ends it
    assert len({c["p_by"] for c in claims}) == 1
    assert all(c["p_by"].startswith(f"embed:{os.getpid()}:") for c in claims)
    assert sorted(memory.db.embedded) == [f"m{i}" for i in range(7)]


async def test_a_page_is_embedded_shortest_first_and_stored_while_the_next_batch_runs(pipeline, monkeypatch):
    make, _ = pipeline
    monkeypatch.setattr(models, "BATCH", 2)
    memory = make([{"id": f"m{n}", "content": "x" * n} for n in (9, 1, 8, 2, 5)], lambda texts: [[1.0]] * len(texts))
    batches, stored = [], []

    async def passages(texts):
        batches.append([len(t) for t in texts])
        if len(batches) == 3:  # the probe, the first batch, this one: the first is stored before this one ends
            await until(lambda: set(memory.db.embedded) == {"m1", "m2"})
            stored.append(1)
        return [[float(len(t))] for t in texts]

    monkeypatch.setattr(memory, "passages", passages)
    assert await memory.embed_pass() is False
    assert batches[1:] == [[1, 2], [5, 8], [9]] and stored == [1]
    assert memory.db.embedded == {f"m{n}": [float(n)] for n in (1, 2, 5, 8, 9)}  # each row its own vector


async def test_a_database_failure_while_storing_ends_the_pass(pipeline, monkeypatch):
    make, _ = pipeline
    monkeypatch.setattr(models, "BATCH", 1)
    memory = make([{"id": f"m{n}", "content": "x" * n} for n in (1, 2, 3)], lambda texts: [[1.0]] * len(texts))
    original = memory.db.rpc

    async def rpc(name, **a):
        if name == "memory_embedded":
            raise ConnectionError
        return await original(name, **a)

    memory.db.rpc = rpc
    with pytest.raises(ConnectionError):  # the loop backs off; no row is marked for the database's fault
        await memory.embed_pass()
    assert memory.db.failed == []


async def test_failure_is_reported_once_and_row_waits(pipeline):
    make, reports = pipeline

    def passages(texts):
        if any("BAD" in t for t in texts):
            raise ValueError("refused")
        return [[1.0]] * len(texts)

    memory = make([{"id": "good", "content": "fine"}, {"id": "bad", "content": "BAD text"}], passages)
    assert await memory.embed_pass() is False  # the failure is marked, so the loop needs no backoff of its own
    memory.db.todo = [{"id": "bad", "content": "BAD text"}]  # its wait is over
    assert await memory.embed_pass() is False
    assert memory.db.failed == [("bad", "embedding failed: ValueError")] * 2
    assert list(memory.db.embedded) == ["good"]
    assert len(reports) == 1 and "ValueError" in reports[0] and "BAD" not in reports[0]  # one report per run
    assert "backoff up to 1 h" in reports[0]


async def test_missing_models_claim_nothing(pipeline, monkeypatch):
    make, reports = pipeline

    def missing():
        raise compute.ModelsMissing(Path("bge-m3"))

    memory = make([{"id": "a", "content": "x"}], lambda texts: [[1.0]])
    monkeypatch.setattr(models, "require_embedder", missing)
    assert await memory.embed_pass() is True
    assert memory.db.calls == [] and memory.db.updates == []  # no claim, no release: no write at all
    assert await memory.blocked() is not None
    assert len(reports) == 1 and "backoff up to 1 h" in reports[0]
    assert await memory.embed_pass() is True
    assert len(reports) == 1  # once per run of failures


async def test_load_failure_claims_nothing_and_backs_off(pipeline):
    make, reports = pipeline

    def passages(texts):
        raise RuntimeError("the folder is broken")  # the model files are there, the pipeline does not load

    memory = make([{"id": "a", "content": "x"}], passages)
    assert await memory.embed_pass() is True  # the loop backs off; no claim and no release every 30 s
    assert memory.db.calls == [] and memory.db.updates == []
    assert "RuntimeError" in (await memory.blocked() or "")  # a watch wake keeps the backoff while the cause stands
    assert len(reports) == 1 and "RuntimeError" in reports[0]
    assert await memory.embed_pass() is True
    assert len(reports) == 1  # once per run of failures


async def test_a_loaded_embedder_is_probed_once(pipeline):
    make, _ = pipeline
    seen = []

    def passages(texts):
        seen.append(texts)
        return [[1.0]] * len(texts)

    memory = make([{"id": "a", "content": "x"}], passages)
    assert await memory.embed_pass() is False
    memory.db.todo = [{"id": "c", "content": "z"}]
    assert await memory.embed_pass() is False
    assert seen == [[memory_main.LOAD_PROBE], ["x"], ["z"]]  # the probe ran once, before the first claim


class DocDb:
    """The document RPCs of one extraction pass: one document of three chunks, then nothing."""

    def __init__(self):
        self.docs = [{"id": "d1", "title": "T", "uri": "file:///a.md", "writer": "owner", "created_at": "x"}]
        self.calls = []

    async def rpc(self, name, **a):
        self.calls.append((name, a))
        if name == "memory_claim_extract":
            return []
        if name == "document_claim_extract":
            docs, self.docs = self.docs[: a["p_limit"]], self.docs[a["p_limit"] :]
            return docs
        return None

    async def select(self, table, **eq):
        assert table == "memories" and eq["document_id"] == "d1"
        return [{"seq": i, "content": f"chunk {i}"} for i in range(3)]


async def test_document_extracted_once_not_per_chunk(pipeline, monkeypatch):
    memory = RealMemory(DocDb())
    prompts = []

    async def run_document(chain, prompt):
        prompts.append(prompt)
        return {"description": "D.", "episodes": [{"content": "e"}], "entities": [], "relations": [], "links": []}

    async def chain():
        return None

    monkeypatch.setattr(memory_main.extract, "run_document", run_document)
    monkeypatch.setattr(memory, "chain", chain)
    assert await memory.extract_pass() is False
    assert len(prompts) == 1  # one model call for the three chunks (one window)
    names = [n for n, _ in memory.db.calls]
    applies = [a for n, a in memory.db.calls if n == "document_apply_extraction"]
    assert len(applies) == 1 and applies[0]["p"]["document"] == "d1" and applies[0]["p"]["description"] == "D."
    assert names.index("document_claim_extract") > names.index("memory_claim_extract")  # documents after memories


async def test_document_failure_is_marked_on_the_document(pipeline, monkeypatch):
    _, reports = pipeline
    memory = RealMemory(DocDb())

    async def run_document(chain, prompt):
        raise memory_main.extract.ExtractError("the answer is not JSON")

    async def chain():
        return None

    monkeypatch.setattr(memory_main.extract, "run_document", run_document)
    monkeypatch.setattr(memory, "chain", chain)
    assert await memory.extract_pass() is False  # marked: the backoff is in the row
    assert any(
        n == "document_failed"
        and a["p_id"] == "d1"
        and a["p_problem"] == "the answer is not JSON"
        and a["p_claim"].startswith("extract:")
        for n, a in memory.db.calls
    )
    assert len(reports) == 1


class Sections:
    """A document of `n` sections whose model calls a test ends one by one, in any order."""

    def __init__(self, monkeypatch, n: int):
        self.memory = RealMemory(DocDb())
        self.asked: list[int] = []  # the sections whose call began, in order
        self.cut: list[int] = []  # the calls that were cancelled
        self.answers: dict[int, asyncio.Future] = {}

        async def select(table, **eq):
            return [{"seq": i, "content": f"chunk {i}"} for i in range(n * memory_main.extract.EXTRACT_WINDOW_CHUNKS)]

        async def update(table, values, **eq):
            self.memory.db.calls.append((f"update {table}", eq))

        async def run_document(chain, prompt):
            i = int(prompt.split("Part ")[1].split(" of ")[0])
            self.asked.append(i)
            self.answers[i] = asyncio.get_running_loop().create_future()
            try:
                return await self.answers[i]
            except asyncio.CancelledError:
                self.cut.append(i)
                raise

        async def chain():
            return None

        monkeypatch.setattr(self.memory.db, "select", select)
        monkeypatch.setattr(self.memory.db, "update", update, raising=False)
        monkeypatch.setattr(memory_main.extract, "run_document", run_document)
        monkeypatch.setattr(self.memory, "chain", chain)
        monkeypatch.setattr(self.memory, "name_vectors", lambda entities: asyncio.sleep(0))

    async def answer(self, i: int, episode: str) -> None:
        self.answers[i].set_result(
            {
                "description": f"D{i}.",
                "episodes": [{"content": episode}],
                "relations": [],
                "entities": [{"ref": "a", "name": "Mina", "type": "person", "aliases": [f"M{i}"]}],
                "links": [{"episode": 0, "ref": "a"}],
            }
        )
        await asyncio.sleep(0.01)

    async def fail(self, i: int, error: Exception) -> None:
        self.answers[i].set_exception(error)
        await asyncio.sleep(0.01)

    def called(self, name: str) -> list[dict]:
        return [a for n, a in self.memory.db.calls if n == name]


def limited(at: datetime) -> Exception:
    return memory_main.extract.ModelsLimited(ChainExhausted(at, ["usage limit"]))


async def test_two_sections_are_read_at_a_time_and_stored_in_document_order(pipeline, monkeypatch):
    doc = Sections(monkeypatch, 4)
    job = asyncio.create_task(doc.memory.extract_pass())
    await until(lambda: len(doc.asked) == 2)
    await asyncio.sleep(0.02)
    assert doc.asked == [1, 2]  # never a third beside them
    await doc.answer(2, "two")
    assert doc.asked == [1, 2, 3]
    await doc.answer(3, "the same fact")
    await doc.answer(4, "the same fact")
    assert not doc.called("document_apply_extraction")  # the first section is still being read
    await doc.answer(1, "one")
    assert await asyncio.wait_for(job, 2) is False
    (stored,) = doc.called("document_apply_extraction")  # one store, equal to the one made section by section
    p = stored["p"]
    assert p["description"] == "D1."
    assert [e["content"] for e in p["episodes"]] == ["one", "two", "the same fact", "the same fact"]
    assert [(e["name"], e["aliases"]) for e in p["entities"]] == [("Mina", ["M1", "M2", "M3", "M4"])]
    assert [k["episode"] for k in p["links"]] == [0, 1, 2, 3]


async def test_a_failed_section_starts_no_more_and_cuts_no_other(pipeline, monkeypatch):
    _, reports = pipeline
    doc = Sections(monkeypatch, 4)
    job = asyncio.create_task(doc.memory.extract_pass())
    await until(lambda: len(doc.asked) == 2)
    await doc.fail(2, memory_main.extract.ExtractError("the second"))
    assert not job.done() and not doc.called("document_failed")  # the claim is held while a call of it runs
    await doc.fail(1, memory_main.extract.ExtractError("the first"))
    assert await asyncio.wait_for(job, 2) is False
    assert doc.asked == [1, 2] and doc.cut == []
    (failed,) = doc.called("document_failed")
    assert failed["p_problem"] == "the first"  # by the document's order, whichever failed first
    assert len(reports) == 1 and not doc.called("document_apply_extraction")


@pytest.mark.parametrize("first", [1, 2])
async def test_a_refused_section_starts_no_more_and_leaves_the_document_unmarked(pipeline, monkeypatch, first):
    """The models' limit wins over another section's failure: a marked document would let the pass ask again."""
    _, reports = pipeline
    doc = Sections(monkeypatch, 4)
    doc.memory.db.docs.append({**doc.memory.db.docs[0], "id": "d2"})
    job = asyncio.create_task(doc.memory.extract_pass())
    await until(lambda: len(doc.asked) == 2)
    reset = datetime.now(UTC) + timedelta(hours=1)
    await doc.fail(first, limited(reset))
    await doc.fail(3 - first, memory_main.extract.ExtractError("not JSON"))
    assert await asyncio.wait_for(job, 2) is True
    assert doc.memory.limited_until == reset and doc.asked == [1, 2]
    assert not doc.called("document_failed") and doc.called("update documents")  # unmarked and released
    assert len(doc.memory.db.docs) == 1  # the next document was not claimed
    assert len(reports) == 1 and "usage limit" in reports[0]


async def test_a_stop_cuts_both_sections_before_the_claim_is_freed(pipeline, monkeypatch):
    doc = Sections(monkeypatch, 4)
    job = asyncio.create_task(doc.memory.extract_pass())
    await until(lambda: len(doc.asked) == 2)
    doc.memory.stopped.set()
    assert await asyncio.wait_for(job, 2) is False
    assert sorted(doc.cut) == [1, 2] and doc.asked == [1, 2]
    assert doc.called("update documents") and not doc.called("document_failed")


async def test_document_retry_wakes(run):
    _, _, _, wake_ifs = run
    await until(lambda: ("documents", "UPDATE") in wake_ifs)
    assert wake_ifs[("documents", "UPDATE")] is memory_main.retried  # the same wake_if as the memories watch


async def test_embed_pass_checks_near_duplicate(pipeline):
    make, _ = pipeline
    memory = make([{"id": "a", "content": "one"}, {"id": "b", "content": "two"}], lambda texts: [[1.0]] * len(texts))
    assert await memory.embed_pass() is False
    names = [(n, a.get("p_id")) for n, a in memory.db.calls if n in ("memory_embedded", "memory_near_duplicate")]
    assert names == [
        ("memory_embedded", "a"),
        ("memory_near_duplicate", "a"),
        ("memory_embedded", "b"),
        ("memory_near_duplicate", "b"),
    ]
    checks = [a for n, a in memory.db.calls if n == "memory_near_duplicate"]
    assert {c["p_cosine"] for c in checks} == {0.95}


async def test_a_failed_near_duplicate_check_keeps_the_embedding(pipeline):
    make, _ = pipeline
    memory = make([{"id": "a", "content": "one"}], lambda texts: [[1.0]] * len(texts))
    original = memory.db.rpc

    async def rpc(name, **a):
        if name == "memory_near_duplicate":
            raise RuntimeError("boom")
        return await original(name, **a)

    memory.db.rpc = rpc
    assert await memory.embed_pass() is False
    assert list(memory.db.embedded) == ["a"] and memory.db.failed == []


async def test_chain_from_memory_model_then_core(monkeypatch, tmp_path):
    monkeypatch.setattr(memory_main, "WORKSPACE", tmp_path)

    class SettingDb:
        own, core_model = None, {"provider": "anthropic", "model": "core-model"}

        async def setting(self, key):
            assert key == "memory.model"
            return self.own

        async def core(self):
            return {"model": self.core_model}

    db = SettingDb()
    memory = RealMemory(db)
    first = await memory.chain()
    assert first.pair == {"provider": "anthropic", "model": "core-model"}
    assert await memory.chain() is first  # the same pair keeps its chain (and its limits)
    db.own = {"provider": "google", "model": "gemini-2.5-flash"}
    assert (await memory.chain()).pair == db.own
    db.own = db.core_model = None
    with pytest.raises(
        memory_main.extract.ExtractError, match="^no model: setting memory.model is null and Core has no model$"
    ):
        await memory.chain()


def test_the_loopback_client_times_out_on_silence_only():
    timeout = loopback.client().timeout
    assert timeout.read == loopback.LOOPBACK_SILENCE_SECONDS
    assert (timeout.connect, timeout.write, timeout.pool) == (None, None, None)


async def test_a_stalled_pass_stops_the_alive_answer(monkeypatch):
    memory, now = RealMemory(None), [1000.0]
    monkeypatch.setattr(memory_main.time, "monotonic", lambda: now[0])
    app = server.loopback_app(None, memory.stalled)

    async def status():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            return (await http.get("/alive")).status_code

    assert await status() == 200  # waiting for work
    memory.progress("extraction")
    now[0] += memory_main.WORK_STALL_SECONDS - 1
    assert await status() == 200
    now[0] += 2
    assert await status() == 503  # no progress for WORK_STALL_SECONDS: no beat, the supervisor restarts it
    memory.progress("extraction")
    assert await status() == 200
    memory.done("extraction")
    now[0] += 10 * memory_main.WORK_STALL_SECONDS
    assert await status() == 200


async def test_waiting_for_a_conversation_is_no_stall_and_hides_none(monkeypatch):
    memory, now, waits = RealMemory(None), [1000.0], []
    monkeypatch.setattr(memory_main.time, "monotonic", lambda: now[0])
    memory.progress("embedding")
    memory.progress("extraction")
    memory.voice_open.set()

    async def sleep(seconds):
        now[0] += memory_main.WORK_STALL_SECONDS / 2
        waits.append(seconds)
        if len(waits) == 4:
            memory.voice_open.clear()

    running = memory_main.RUNNING.set("embedding")
    try:
        await memory.wait_voice(sleep=sleep)
    finally:
        memory_main.RUNNING.reset(running)
    assert memory.stalled()  # the other pass did hang
    memory.done("extraction")
    assert not memory.stalled()


async def test_a_drive_download_keeps_its_drive_name_as_title(monkeypatch, tmp_path):
    """The download is parsed under a random name of Clark's, which must not become the title."""
    monkeypatch.setattr(ingest_drive, "INGEST_DIR", tmp_path)

    class Api:
        async def download(self, url, dest, *, params=None):
            dest.write_text("the plan", encoding="utf-8")

    async def parse(path):
        return path.read_text(encoding="utf-8")

    file = {"id": "f1", "mimeType": "text/plain", "name": "Plan.txt"}
    assert await ingest.Ingest(None, parse).drive.text(Api(), file) == ("Plan.txt", "the plan")
    assert list(tmp_path.iterdir()) == []


async def test_the_emergency_stop_cuts_extraction_and_frees_its_claim(pipeline, monkeypatch):
    memory = RealMemory(DocDb())
    ended, updates, began = [], [], asyncio.Event()

    async def run_document(chain, prompt):
        began.set()
        try:
            await asyncio.Event().wait()  # the model call under way
        finally:
            ended.append(1)

    async def nothing():
        return None

    async def update(table, values, **eq):
        updates.append((table, eq["claimed_by"].split(":")[0]))

    memory.db.update = update
    monkeypatch.setattr(memory_main.extract, "run_document", run_document)
    monkeypatch.setattr(memory, "chain", nothing)
    job = asyncio.create_task(memory.extract_pass())
    await asyncio.wait_for(began.wait(), 5)
    memory.stopped.set()
    assert await asyncio.wait_for(job, 2) is False
    assert ended == [1] and ("documents", "extract") in updates  # free at once, its row unmarked
    assert not any(n == "document_failed" for n, _ in memory.db.calls)
    claims = len(memory.db.calls)
    assert await memory.extract_pass() is False and len(memory.db.calls) == claims  # nothing starts during the stop


async def test_extraction_goes_on_when_the_emergency_stop_ends(run, monkeypatch):
    monkeypatch.setattr(memory_main, "ESTOP_POLL_SECONDS", 0.01)
    memory, _, updates, _ = run
    memory.stopped.set()
    before = memory.extracts
    await updates.put("update")
    await asyncio.sleep(0.2)
    assert memory.extracts == before
    memory.stopped.clear()
    await until(lambda: memory.extracts > before)


async def test_extractions_tokens_are_recorded():
    from clark.memory.worker import extract
    from clark.providers.base import ModelChain, TextDelta, Usage

    rows = []

    class Db:
        async def insert(self, table, row):
            rows.append((table, row["input"]))

        async def select(self, table, **eq):
            return []

    class Provider:
        async def stream(self, system, transcript, tools, events):
            await events.usage("local", "m", Usage(7, 1, 0, 0))
            yield TextDelta('{"entities": [], "relations": [], "judgments": []}')

    await extract.run(ModelChain({"provider": "local", "model": "m"}, lambda e: Provider(), db=Db()), "p")
    assert rows == [("usage", 7)]
