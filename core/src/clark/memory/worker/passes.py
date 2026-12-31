"""The memory process's work: embeds new memories, extracts their entities and relations, and applies the
extractor's duplicate, supersede and contradiction judgments (D-CF)."""

import asyncio
import functools
import logging
import os
import time
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from clark.common.runtime import DATA_ROOT
from clark.kernel import compute
from clark.kernel.keys import KeyStore
from clark.kernel.live import follow_conversation, follow_estop, watch
from clark.kernel.proc import OncePerRun, core_error
from clark.memory import models
from clark.memory.worker import extract, ingest
from clark.memory.worker.claims import held
from clark.providers.base import ModelChain
from clark.providers.factory import default_factory

log = logging.getLogger("clark.memory.worker")

VOICE_POLL_SECONDS = 0.02  # how often GPU embedding waiting for an open voice conversation looks again
ESTOP_POLL_SECONDS = 1  # how often extraction held by the emergency stop looks again
PAGE = 500  # rows per claim call; a page shorter than this ends the pass
RETRY_FIRST_SECONDS = 30  # after a pass that failed without marking rows, the next one is this far off, doubling ...
RETRY_MAX_SECONDS = 3600  # ... up to this; a clean pass starts over. A row marked by memory_failed waits the same way
NEAR_DUPLICATE_COSINE = 0.95  # memory_near_duplicate: at or above this a new memory and an active one are duplicates
LEASE = timedelta(minutes=10)  # memory_claim_*: a claim this old is free
WORK_STALL_SECONDS = 600  # a pass this long without a claimed page, row or document window is hung
LOAD_PROBE = "load check"  # embedded once, before the first claim, so a model that does not load costs no claim
SECTIONS_AT_ONCE = 2  # model calls side by side for one document (extract_sections)
WORKSPACE = DATA_ROOT / "runtime" / "memory"  # claude_sdk's cwd; the extractor has no tools
RUNNING: ContextVar[str | None] = ContextVar("running", default=None)  # the pass this task runs (`guarded`)


def why_failed(e: BaseException) -> str:
    """Why a pass failed, for the row's problem and the report to Core: never the memory's text, so a class name
    stands for anything unexpected. A database error adds its code (PGRST003 a pool timeout, P0001 a refusal by
    `memory_apply_extraction`), which the class name alone hides: 2026-12-27 16:01 left only "APIError"."""
    if isinstance(e, extract.ExtractError):
        return e.reason
    code = getattr(e, "code", None)  # postgrest's APIError; never `message`, which may quote the payload
    return f"{type(e).__name__} {code}" if isinstance(code, str) and code else type(e).__name__


def retried(payload: dict) -> bool:
    """The `wake_if` of the UPDATE watches (a `memory_processing` job, a document): true for a row with a problem whose
    wait was cleared and that nothing holds, which is what `memory_retry` and `document_retry` write. Never the
    passes' own updates: a claim sets claimed_by, a failure sets retry_at, a success clears the problem. An unknown
    shape wakes."""
    record = (payload.get("data") or {}).get("record")
    if not isinstance(record, dict):
        return True
    key = "problem" if "problem" in record else "extract_problem"
    if key not in record:
        return True
    return bool(record[key]) and record.get("retry_at") is None and record.get("claimed_by") is None


class Memory:
    def __init__(self, db):
        self.db = db
        # D-R, one report per source: a row that keeps failing and the models' limit never hide each other.
        self.embed_report, self.extract_report, self.limits_report = OncePerRun(), OncePerRun(), OncePerRun()
        self.limited_until: datetime | None = None  # set by an extraction pass that found every model limited
        self.refused: frozenset[str] = frozenset()  # with it: the keys that failed without a reset time
        self.load_failure: str | None = None  # why the embedder did not load; None once it did
        self._loaded = False
        self._chain: ModelChain | None = None
        # An open voice conversation (live.follow_conversation): GPU embedding waits for its close
        self.voice_open = asyncio.Event()
        self.stopped = asyncio.Event()  # the emergency stop (live.follow_estop): no extraction, its model calls are cut
        self._working: dict[str, float] = {}  # a running pass -> the monotonic time of its last progress

    def progress(self, what: str) -> None:
        self._working[what] = time.monotonic()

    def done(self, what: str) -> None:
        self._working.pop(what, None)  # waiting for work is never a stall

    def stalled(self) -> bool:
        """A pass with no progress for WORK_STALL_SECONDS: the process's `alive` beat stops, so the supervisor
        restarts it. A loop waiting for work is never stalled."""
        now = time.monotonic()
        return any(now - at > WORK_STALL_SECONDS for at in self._working.values())

    async def report(self, once: OncePerRun, what: str, reason: str, no_key: bool = False) -> None:
        after = " (not before the models' limit resets)" if once is not self.embed_report and not no_key else ""
        await once.failed(
            lambda: core_error(
                self.db,
                (
                    f"The memory process cannot {what}: {reason}. It tries again with backoff up to 1 h{after}; "
                    "this is reported once per run of failures."
                ),
            )
        )

    async def passages(self, texts: list[str]) -> list[list[float]]:
        return await models.MODELS.passages(self.db, texts, self.wait_voice)

    async def name_vectors(self, entities: list[dict]) -> None:
        """Puts each name's bge-m3 vector on its entity, for the name-vector match."""
        if entities:
            for entity, vector in zip(entities, await self.passages([e["name"] for e in entities]), strict=True):
                entity["embedding"] = vector

    async def wait_voice(self, sleep=asyncio.sleep) -> None:
        """Returns once no voice conversation is open (live.follow_conversation: only while `voice` is alive;
        docs/research/memory-eval.md). The pass that waits is not hung, however long the owner talks."""
        while self.voice_open.is_set():
            if (what := RUNNING.get()) is not None:
                self.progress(what)
            await sleep(VOICE_POLL_SECONDS)

    async def chain(self) -> ModelChain:
        """Setting `memory.model`, else Core's model; a new chain when the pair changes."""
        pair = await self.db.setting("memory.model") or (await self.db.core())["model"]
        if not pair:
            raise extract.ExtractError("no model: setting memory.model is null and Core has no model")
        if self._chain is None or self._chain.pair != pair:
            WORKSPACE.mkdir(parents=True, exist_ok=True)
            factory = functools.partial(default_factory, workspace=str(WORKSPACE))
            self._chain = ModelChain(pair, factory, keys=KeyStore(self.db), db=self.db)
        return self._chain

    async def until_models(self, at: datetime) -> None:
        """Waits until `at`, or until a key can serve before it (the owner added or replaced one)."""
        await (await self.chain()).until_ready(at, self.refused)

    async def next_retry(self) -> datetime | None:
        """When a waiting row is due or a claim ends (memory_next_retry); a time already past means something is due."""
        value = await self.db.rpc("memory_next_retry")
        return datetime.fromisoformat(value) if value else None

    def missing(self) -> str | None:
        try:
            models.require_embedder()
        except compute.ModelsMissing as e:
            return str(e)
        return None

    async def blocked(self) -> str | None:
        """Why embedding cannot run at all (the model files are missing, or they do not load), else None."""
        return self.missing() or self.load_failure

    async def loads(self) -> bool:
        """Loads the embedder once, with one short text, before anything is claimed. A failure is reported and
        remembered (`blocked`); the next pass tries again."""
        if self._loaded:
            return True
        try:
            await self.passages([LOAD_PROBE])
        except Exception as e:  # noqa: BLE001 - the cause is the report
            self.load_failure = f"{type(e).__name__}: {e}"[:300]
            log.warning("the embedding model does not load: %s", self.load_failure)
            await self.report(self.embed_report, "embed new memories", self.load_failure)
            return False
        self._loaded, self.load_failure = True, None
        return True

    async def release(self, by: str) -> None:
        """Frees what `by` holds at once. Its lease is ended, the claim stays set: clearing `claimed_by` would look to
        the retry watch like a row retried by the owner."""
        ended = (datetime.now(UTC) - LEASE - timedelta(minutes=1)).isoformat()
        await self.db.update("memory_processing", {"claimed_at": ended}, claimed_by=by)
        await self.db.update("documents", {"claimed_at": ended}, claimed_by=by)

    async def embed_pass(self) -> bool:
        """Embeds every due unembedded memory, a claimed page at a time. True when it failed without marking a row
        (the models are missing): the loop backs off."""
        by = f"embed:{os.getpid()}:{uuid4()}"
        if reason := self.missing():  # before any claim: a missing model must cost no write
            log.warning("embedding is blocked: %s", reason)
            await self.report(self.embed_report, "embed new memories", reason)
            return True
        if not await self.loads():  # the folder is there but does not load: back off, claim nothing
            return True
        while True:
            self.progress("embedding")
            page = await self.db.rpc("memory_claim_embed", p_by=by, p_limit=PAGE)
            async with held(self.db, by):
                left = bool(page) and await self.embed(page, by)
            if left or len(page) < PAGE:
                return left

    async def extract_pass(self) -> bool:
        """Extracts every due embedded memory, oldest first, one claim per model call (a claim never outlives its
        work; a document's sections share one). Memories go one at a time: each is compared with the ones before
        it. A chain with every model limited ends the pass, sets `limited_until` and returns True: the rest waits
        for the reset unmarked (D-AA). The emergency stop cuts it at once, its rows unmarked and free."""
        if self.stopped.is_set():
            return False
        by = f"extract:{os.getpid()}:{uuid4()}"
        work, stop = asyncio.ensure_future(self._extract(by)), asyncio.ensure_future(self.stopped.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                return work.result()
        finally:
            work.cancel()
            stop.cancel()
            await asyncio.gather(work, stop, return_exceptions=True)
        await self.release(by)
        return False

    async def _extract(self, by: str) -> bool:
        self.limited_until = None
        failed = False
        try:
            while rows := await self.db.rpc("memory_claim_extract", p_by=by, p_limit=1):
                self.progress("extraction")
                async with held(self.db, by):
                    failed = not await self.extract_one({**rows[0], "_claim": by}) or failed
            while rows := await self.db.rpc("document_claim_extract", p_by=by, p_limit=1):  # documents after memories
                self.progress("extraction")
                async with held(self.db, by):
                    failed = not await self.extract_document({**rows[0], "_claim": by}) or failed
        except extract.ModelsLimited as e:
            log.warning("extraction waits for the models' limit: %s", e.reason)
            self.limited_until, self.refused = e.earliest_reset, e.refused
            await self.release(by)
            await self.report(self.limits_report, "extract memories", e.reason, e.no_key)
            return True
        self.limits_report.ok()  # a pass that got through without the limit
        if not failed:  # D-R: the run of failures ends only with a pass that leaves none, not at another's success
            self.extract_report.ok()
        return False

    async def embed(self, todo: list[dict], by: str) -> bool:
        """Embeds `todo` a batch at a time and stores each batch while the next one is on the device, so the first
        memories of a long page are searchable before its last. Shortest first: a batch is padded to its longest text.
        True when it failed without marking rows: missing models fail every row alike, are reported and release the
        claims."""
        todo = sorted(todo, key=lambda r: len(r["content"]))
        storing: asyncio.Task[bool] | None = None  # one at a time: two at once could mark the same pair twice
        ok = True
        try:
            for i in range(0, len(todo), models.BATCH):
                self.progress("embedding")
                rows = todo[i : i + models.BATCH]
                try:
                    vectors = await self.passages([r["content"] for r in rows])
                except compute.ModelsMissing as e:
                    log.warning("embedding %d memories failed: %s", len(todo) - i, e)
                    if storing:
                        await storing
                    await self.report(self.embed_report, "embed new memories", str(e))
                    await self.release(by)
                    return True
                except Exception:  # noqa: BLE001 - each row on its own in _store_vectors
                    vectors = None
                if storing:
                    ok = await storing and ok
                storing = asyncio.create_task(self._store_vectors(rows, vectors, by))
            if storing:
                ok = await storing and ok
        finally:
            if storing:
                storing.cancel()  # this pass was cancelled or failed: nothing goes on behind it
        if ok:
            self.embed_report.ok()
        return False

    async def _store_vectors(self, rows: list[dict], vectors: list[list[float]] | None, by: str) -> bool:
        """Stores a batch. Without `vectors` (the batch failed) it embeds one row at a time, so one text the pipeline
        refuses holds back only its own row (memory_failed marks it: it waits with backoff). False when one did."""
        ok = True
        for i, row in enumerate(rows):
            try:
                vector = vectors[i] if vectors is not None else (await self.passages([row["content"]]))[0]
            except Exception as e:  # noqa: BLE001 - recorded on the row, reported once, retried after its wait
                why = type(e).__name__  # never the memory's text
                log.warning("embedding memory %s failed: %s", row["id"], why)
                if (
                    await self.db.rpc("memory_failed", p_id=row["id"], p_problem=f"embedding failed: {why}", p_claim=by)
                    is False
                ):
                    continue
                await self.report(self.embed_report, "embed new memories", why)
                ok = False
                continue
            if await self.db.rpc("memory_embedded", p_id=row["id"], p_embedding=vector, p_claim=by) is False:
                continue
            try:
                await self.db.rpc("memory_near_duplicate", p_id=row["id"], p_cosine=NEAR_DUPLICATE_COSINE)
            except Exception as e:  # noqa: BLE001 - the embedding is stored; a missed duplicate mark costs nothing else
                log.warning("near-duplicate check of memory %s failed: %s", row["id"], type(e).__name__)
        return ok

    async def extract_one(self, row: dict) -> bool:
        try:
            context = await self.db.rpc("memory_context", p_id=row["id"])
            if context is None:
                return True  # deleted meanwhile
            entities, neighbours = context["entities"], context["neighbours"]
            result = await extract.run(await self.chain(), extract.prompt(row, entities, neighbours))
            extract.check(result, entities, neighbours)
            extract.only_later_supersedes(result, row, neighbours)
            await self.name_vectors([e for e in result["entities"] if e["ref"].startswith("new:")])
            await self.db.rpc("memory_apply_extraction", p={"memory": row["id"], **result}, p_claim=row["_claim"])
        except extract.ModelsLimited:
            raise  # the pass ends; the row stays unmarked
        except Exception as e:  # noqa: BLE001 - recorded on the row, reported, retried after its wait
            why = why_failed(e)
            # memory_failed marks only a row still unextracted: a lost answer to a committed apply is no failure.
            if await self.db.rpc("memory_failed", p_id=row["id"], p_problem=why, p_claim=row["_claim"]) is False:
                return True
            log.warning("extracting memory %s failed: %s", row["id"], why)
            await self.report(self.extract_report, "extract memories", why)
            return False
        return True

    async def extract_sections(self, prompts: list[str]) -> list[dict]:
        """The answer to each prompt, in the prompts' order, SECTIONS_AT_ONCE calls at a time. A section's prompt holds
        nothing of another's answer, so only the calls overlap. After a failure no call starts; one under way ends
        (its tokens are recorded then). The models' limit is raised before any other failure: a document marked for
        that one would let the pass go on and ask the limited models again."""
        chain = await self.chain()
        waiting = iter(enumerate(prompts))
        answers: dict[int, dict] = {}
        failures: dict[int, Exception] = {}

        async def read() -> None:
            for i, prompt in waiting:
                self.progress("extraction")
                try:
                    answers[i] = await extract.run_document(chain, prompt)
                except Exception as e:  # noqa: BLE001 - raised below, once no call is under way
                    failures[i] = e
                if failures:
                    return

        async with asyncio.TaskGroup() as tasks:  # a stop cuts them all and waits for their end
            for _ in range(SECTIONS_AT_ONCE):
                tasks.create_task(read())
        if failures:
            raise failures[min(failures, key=lambda i: (not isinstance(failures[i], extract.ModelsLimited), i))]
        return [answers[i] for i in range(len(prompts))]

    async def extract_document(self, row: dict) -> bool:
        """One model call per window of chunks, so every chunk is read, then one apply of the merged answers: the
        description, the owner-relevant episodes, their entities and relations (D-DE)."""
        try:
            chunks = await self.db.select("memories", order="seq", columns="seq,content", document_id=row["id"])
            result = extract.merge(await self.extract_sections(extract.document_prompts(row, chunks)))
            await self.name_vectors(result["entities"])
            await self.db.rpc("document_apply_extraction", p={"document": row["id"], **result}, p_claim=row["_claim"])
        except extract.ModelsLimited:
            raise  # the pass ends; the document stays unmarked
        except Exception as e:  # noqa: BLE001 - recorded on the document, reported, retried after its wait
            why = why_failed(e)
            if await self.db.rpc("document_failed", p_id=row["id"], p_problem=why, p_claim=row["_claim"]) is False:
                return True
            log.warning("extracting document %s failed: %s", row["id"], why)
            await self.report(self.extract_report, "extract documents", why)
            return False
        return True


async def run(db, memory: Memory) -> None:
    """Two loops: embedding never waits behind extraction's model calls (a new memory is searchable by meaning at
    once); embedding wakes extraction, and extraction waits out an exhausted chain (D-AA). A loop sleeps until a
    wake, or until the database says a retry or a claim's end is due (never forever with work waiting)."""
    embed_wake, extract_wake = asyncio.Event(), asyncio.Event()
    embed_wake.set()

    async def follow(event: str, table: str, wake_if=None) -> None:
        # Inserts, and a retry the owner asked for; the passes' own updates (claims, vectors, failures) never wake.
        async for _ in watch(db, table, None, event=event, wake_if=wake_if):
            embed_wake.set()
            if event == "UPDATE":
                extract_wake.set()

    async def woken(wake: asyncio.Event, left: bool, streak: int, blocked=None) -> int:
        """Waits for `wake` or the next due time; returns the count of backoff steps taken in a row. While the last
        pass failed without marking rows and `blocked` still gives a cause, a wake (the watch's 30 s safety read,
        an insert) does not end the wait: only the end of the backoff or a changed cause does."""
        try:
            due = await memory.next_retry()
        except Exception:  # DB down: look again after the backoff
            log.exception("reading the next retry failed")
            due, left = None, True
        delay = None if due is None else (due - datetime.now(UTC)).total_seconds()
        late = delay is not None and delay <= 0  # something is due (or a claim ended) yet the last pass left it
        if left or late:
            backoff = min(RETRY_FIRST_SECONDS * 2 ** min(streak, 20), RETRY_MAX_SECONDS)
            delay = backoff if delay is None or late else min(delay, backoff)
            streak += 1
        else:
            streak = 0
        if left:
            log.warning("the memory process waits %s s before it tries again", round(delay or 0, 1))
        deadline = None if delay is None else time.monotonic() + delay
        while True:
            try:
                await asyncio.wait_for(wake.wait(), None if deadline is None else max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                break
            wake.clear()
            if not (left and blocked and await blocked()):
                break
        wake.clear()
        return streak

    async def guarded(one_pass, name: str) -> bool:
        running = RUNNING.set(name)
        memory.progress(name)
        try:
            return await one_pass()
        except Exception:  # DB down: the next wake (at least the backoff) tries again
            log.exception("the %s pass failed", name)
            return True
        finally:
            RUNNING.reset(running)  # the loop's task goes on: outside a pass there is no name
            memory.done(name)

    async def embedding() -> None:
        left, streak = False, 0
        while True:
            streak = await woken(embed_wake, left, streak, memory.blocked)
            left = await guarded(memory.embed_pass, "embedding")
            extract_wake.set()  # its vectors make rows extractable

    async def extracting() -> None:
        left, streak = False, 0
        while True:
            if memory.limited_until is not None:  # no pass before the reset; a wake meanwhile is caught by the next
                first = datetime.now(UTC) + timedelta(seconds=RETRY_FIRST_SECONDS)
                try:
                    await memory.until_models(max(first, memory.limited_until))
                except Exception:  # DB down: look again after the backoff
                    log.exception("waiting for the models' limit failed")
                    await asyncio.sleep(RETRY_FIRST_SECONDS)
                extract_wake.clear()
            else:
                streak = await woken(extract_wake, left, streak)
            while memory.stopped.is_set():
                await asyncio.sleep(ESTOP_POLL_SECONDS)
            left = await guarded(memory.extract_pass, "extraction")

    memory.stopped.set()  # until the first read shows the emergency stop off
    async with asyncio.TaskGroup() as tg:
        tg.create_task(follow_estop(db, memory.stopped))
        tg.create_task(follow("INSERT", "memory_content"))
        tg.create_task(follow("UPDATE", "memory_processing", retried))
        tg.create_task(follow("UPDATE", "documents", retried))  # mem.retry on a document
        tg.create_task(follow_conversation(db, memory.voice_open))
        tg.create_task(ingest.Ingest(db).run())  # owner-chosen folders: its failures are its own (logged per pass)
        tg.create_task(embedding())
        tg.create_task(extracting())
