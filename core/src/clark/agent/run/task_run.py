"""One run of an Agent's turns: its tasks claimed, the transcript prepared, model turns through the chain until the
tasks close, park or fail, everything in the ledger.

The process holds one ModelChain (the shared limits). Each conversation has its own chain session (providers and
their sessions). Any Agent but Core runs its open tasks at once, each task in its own sessions row and chain session,
its turns one after another; Core's one conversation is `CoreRun`'s.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from postgrest.exceptions import APIError

from clark.agent import approvals, segments
from clark.agent.context import ToolContext
from clark.agent.conversation import ConversationContext
from clark.agent.ledger import LeaseLost, Ledger
from clark.agent.mcp_client import McpServers
from clark.agent.run import inputs, reports
from clark.agent.run.core_run import CORE, CORE_MARKERS, CoreRun, cancel_once
from clark.agent.run.prompt import group_note
from clark.agent.run.reports import NO_RESULT_REASON, titles
from clark.agent.run.state import CoreState, RunState, core_state
from clark.common.logs import RUN
from clark.kernel.db import Db
from clark.kernel.proc import OncePerRun, core_error
from clark.kernel.status import snapshot
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.providers.base import (
    ChainExhausted,
    ChainSession,
    ContextFull,
    ModelChain,
    TextDelta,
    ThinkingDelta,
    TurnEnd,
    together,
)

log = logging.getLogger(__name__)

NO_RESULT_NOTE = "Close the task with task_done or task_failed."


class TaskRuns:
    """The runs of one Agent's tasks, and what they share: the leases the scheduler beats, the device tasks that
    outlive a run, sessions, messages and reports."""

    def __init__(
        self,
        db: Db,
        agent_row: dict,
        chain: ModelChain,
        ledger: Ledger,
        tools: Callable[[ToolContext], list[ToolSpec]],
    ):
        self.db, self.agent, self.chain, self.ledger = db, agent_row, chain, ledger
        self.tool_factory = tools
        self.mcp: McpServers | None = None  # opened by `run`, for the process's life
        self.id = agent_row["id"]
        self.core = bool(agent_row.get("human_channel"))
        self._wake = asyncio.Event()
        self._tg: asyncio.TaskGroup | None = None
        self._jobs: dict[str, asyncio.Task] = {}  # task id (Core: CORE) -> its run
        self._device_jobs: set[asyncio.Task] = set()  # running device tasks; never cancelled with a run
        self._uncut: dict[asyncio.Task, bool] = {}  # a run in an approved call -> whether it was interrupted meanwhile
        self._active: dict[str, str] = {}  # task id -> the run that holds it; each is heartbeat
        self._progress: dict[str, float] = {}  # task id -> time.monotonic() of the run's last sign of life
        self._beaten: dict[str, float] = {}  # task id -> the `_progress` value its last beat covered
        self._busy: dict[
            str, ConversationContext
        ] = {}  # task id -> the conversation of its run (tools running, or waiting)
        self._thread_counts: dict[str, int] = {}  # thread id -> messages of it this process counted
        self._parked: dict[str, int] = {}  # failed task id -> its `restarts` when it failed
        self._reported: set[str] = set()  # threads reported as looping by this process
        self._retry: asyncio.TimerHandle | None = None  # sets `_wake` when the next held event task is due
        self._group_note = ""  # the group and tree lines of the system prompt, read again at each run (`refresh_group`)
        self._zone: str | None = None  # the owner's zone input items are stamped in (segments.replay), read at each run
        self.core_run = CoreRun(self) if self.core else None

    def wake(self) -> None:
        """Read the agent's work again now."""
        self._wake.set()

    def spawn(self, coro: Coroutine) -> asyncio.Task:
        """In the executor's task group: it ends with `run`."""
        return (self._tg.create_task if self._tg else asyncio.create_task)(coro)

    def core_job(self) -> asyncio.Task | None:
        return self._jobs.get(CORE)

    @contextlib.contextmanager
    def uncut(self) -> Iterator[None]:
        """This run executes a call the owner approved: cut, its effect would be unknown and it is never run again. An
        `interrupt` meanwhile ends the run right after it. A stop, a lost task and a restart still cut at once."""
        job = asyncio.current_task()
        assert job is not None
        self._uncut[job] = False
        try:
            yield
        finally:
            if self._uncut.pop(job):
                cancel_once(job)

    def interrupt(self, job: asyncio.Task) -> None:
        """The owner's words (typed, spoken, an answered call) end this run, or do so after its approved call."""
        if job in self._uncut:
            self._uncut[job] = True
        else:
            cancel_once(job)

    def chain_session(self) -> ChainSession:
        session = self.chain.session(lambda old, new: self._switched(session, old, new))
        return session

    async def _switched(self, session: ChainSession, old: str, new: str) -> None:
        """F20: a turn moved to another entry. A limit or quota says so; any other failure (a 5xx, a key
        problem) is a plain notice. Both are English: system text is English. Core tells itself (D-R): its own `_report`
        would go straight to the owner."""
        body = f"{old} hit its limit, using {new}" if session.switch_was_limit else f"{old} failed, using {new}"
        if self.core:
            await core_error(self.db, body)
        else:
            await self._report(body)

    # --- one run of turns

    async def _run_work(self, tasks: list[dict], conv: ConversationContext | None) -> None:
        """Core passes its one conversation; a task run gets a fresh chain session, closed at the end."""
        own = conv is None
        work = None
        ids = [t["id"] for t in tasks]
        run = str(uuid4())
        if self.core_run:
            self.core_run.running(True)
        try:
            if conv is None:  # `own`: the finally below needs the name set
                conv = ConversationContext(self, self.chain_session())
            conv.run = run
            RUN.set(lambda conv=conv: conv.run)
            log.info("run started for tasks %s", ", ".join(ids))
            work = await self._open(tasks, conv, run)
            await self._prepare(work, conv)
            await self._turns(conv, work)
            if self.core_run:
                await self.core_run.finish(conv, work)
            else:
                await self._finish(conv, work)
        except asyncio.CancelledError:
            # Emergency stop, an owner interrupt or shutdown: not an error. The tasks wait, open, for the next run.
            self._drop(ids)
            try:
                if work and self.core_run and self.core_run.stop_job is asyncio.current_task():
                    await asyncio.shield(self.core_run.end_stopped(work))  # the owner's Stop: nothing runs it again
                else:
                    for task_id in ids:
                        await asyncio.shield(self.ledger.release(task_id, run))
            except Exception:  # left running: the stall sweep reopens them
                log.exception("releasing tasks %s failed", ids)
            raise
        except LeaseLost:  # nothing is released, closed or reported: the new run owns the tasks
            log.warning("lost task %s to the stall sweep", ", ".join(ids))
        except Exception as e:
            log.exception("run of tasks %s failed", ids)  # the full traceback stays in the log only
            # Shielded: event_fail opens the task again, and the scheduler then cuts this run as one that lost its task.
            await asyncio.shield(self._failed(tasks, run, e))
        finally:
            self._drop(ids)
            if work is not None and self.core_run:
                try:
                    await self.core_run.run_end(work)
                except Exception:
                    log.exception("finishing the open span of tasks %s failed", ids)
            if conv is not None:
                conv.work = None
                conv.calls.clear()  # a result arriving after its run ended is ignored; resume notes the call
                conv._device_calls.clear()
                if own:
                    await conv.chain.aclose()
            if self.core_run:
                self.core_run.running(False)

    async def _open(self, tasks: list[dict], conv: ConversationContext, run: str) -> RunState:
        """Claims the tasks for the run and finds or creates their session: from here the run holds them."""
        ids = [t["id"] for t in tasks]

        async def claim() -> None:
            await self.ledger.claim_all(ids, run)  # all or nothing: a failed claim leaves no task running
            for task_id in ids:
                self._hold(task_id, run, conv)

        task_key = None if self.core else ids[0]
        # only the read runs with the claim: nothing is written before it returns
        _, session_id = await together(claim(), self.find_session(task_key))
        segment = None
        if session_id is None:
            session_id, bundle = await together(self._new_session(task_key), segments.bundle_text(self.db, self.agent))
            segment = await segments.start(self.db, session_id, bundle)
            if self.core:  # its one session lasts: a whole read once, which later runs extend (`CoreRun.items`)
                segment = None
        conv.work = (CoreState if self.core_run else RunState)(tasks, session_id, run=run, segment=segment)
        return conv.work

    async def _finish(self, conv: ConversationContext, work: RunState) -> None:
        """Only task_done or task_failed ends a task; one reminder, then the failure is told."""
        if not work.closed and not await self.park(work):
            await self.extra_turn(conv, work, NO_RESULT_NOTE)
            await self.park(work)
        if work.tasks:
            await self.close(work, "failed", {"reason": NO_RESULT_REASON})  # a no-op when the task closed

    async def _failed(self, tasks: list[dict], run: str, e: Exception) -> None:
        self._parked.update(
            (t["id"], t["restarts"]) for t in await reports.fail_events(self.ledger, self._report, tasks, run, e)
        )
        await reports.report_failure(self._report, tasks, e)

    async def park(self, work: RunState) -> bool:
        """The run is ending: a task with a pending approval or an open child goes to `waiting` and leaves the run's
        tasks (the close that follows does not touch it); a decision it has not acted on reopens it for the next run.
        True when no task is left to close."""
        if work.closed:
            return False
        kept = []
        for task in work.tasks:
            if await self.ledger.wait(task["id"], work.run):
                self._drop([task["id"]])
            elif await approvals.outstanding(self.db, task["id"]):  # decided while the run went on
                await self.ledger.release(task["id"], work.run)
                self._drop([task["id"]])
            else:
                kept.append(task)
        parents = [t for t in kept if await self.db.select("tasks", parent_id=t["id"])]
        if parents:  # a child that closed before the wait: the run goes on with its result
            items = await self._transcript(work)

            async def add(role: str, content: dict) -> None:
                await self.ledger.append(work.session, role, content)

            rows = await inputs.subtask_rows(self.db, parents)
            work.subtask_added = (
                await inputs.add_subtasks(self.db, self.id, parents, rows, items, add) or work.subtask_added
            )
        work.tasks = kept
        return not kept

    def _hold(self, task_id: str, run: str, conv: ConversationContext) -> None:
        """The run holds the task: it beats from now, the claim being its first sign of life."""
        self._active[task_id] = run
        self._busy[task_id] = conv
        self._progress[task_id] = time.monotonic()

    def _drop(self, task_ids: list[str]) -> None:
        for task_id in task_ids:
            for table in (self._active, self._progress, self._beaten, self._busy):
                table.pop(task_id, None)

    def mark_progress(self, task_ids: list[str]) -> None:
        """A sign of life of the run holding these tasks; a closed task has no beats left to move."""
        now = time.monotonic()
        for task_id in task_ids:
            if task_id in self._active:
                self._progress[task_id] = now

    async def session(self, task_id: str | None) -> str:
        """The open session of the task, or Core's conversation session (no task); created when missing."""
        return await self.find_session(task_id) or await self._new_session(task_id)

    async def find_session(self, task_id: str | None) -> str | None:
        if task_id:
            rows = await self.db.select(
                "sessions", order="started_at", is_null=("ended_at",), agent_id=self.id, task_id=task_id
            )
        else:
            rows = await self.db.select(
                "sessions", order="started_at", is_null=("ended_at", "task_id"), agent_id=self.id
            )
        return rows[-1]["id"] if rows else None

    async def _new_session(self, task_id: str | None) -> str:
        pair = self.chain.pair
        row = {
            "agent_id": self.id,
            "task_id": task_id,
            "provider": pair["provider"],
            "model": pair["model"],
            "state": "open",
        }
        return (await self.db.insert("sessions", row))["id"]

    async def _transcript(self, work: RunState) -> list[dict]:
        """The current segment's items (`work.items`). The first read takes the whole segment; a later one only the
        items after the last one held. A new segment among them starts the read over."""
        if work.items is not None and work.segment:
            after = {"id": work.items[-1]["id"]} if work.items else None
            more = await self.db.select("transcript_items", order="id", gt=after, session_id=work.session)
            if all(i.get("segment", work.segment["seq"]) == work.segment["seq"] for i in more):
                work.items += more
                return work.items
        work.segment = await segments.current(self.db, work.session, self.agent)
        work.items = await self.db.rpc_rows("segment_items", p_session=work.session, p_seq=work.segment["seq"])
        if self.core_run:
            self.core_run.items = (work.session, work.segment, work.items)  # the same list: later reads extend it
        return work.items

    async def _prepare(self, work: RunState, conv: ConversationContext) -> None:
        """Puts origin messages and events not yet in the transcript into it, and the note on unfinished calls.
        Only messages are `work.origins`: an event has no sender to get the result."""
        core = self.core_run

        async def transcript() -> list[dict]:
            work.items = [] if work.segment else None  # nothing yet in a session just made, else a whole read
            if core:
                await core.warmed()
                if core.items and core.items[0] == work.session:  # only what came after the last run
                    _, work.segment, work.items = core.items
            return await self._transcript(work)  # always at least the tail read: a flush may have stored an item since

        async def mcp_ready() -> None:
            if self.mcp:  # before the decisions: an approved MCP call needs its spec
                await self.mcp.wait_started()
                await self.mcp.refresh()

        async def attention() -> str | None:
            """D-EO: Core's run starts with a line on what needs attention. A failed read costs only the line."""
            if not core:
                return None
            try:
                return (await snapshot(self.db)).attention()
            except Exception:
                log.warning("reading the system state for Core's attention line failed", exc_info=True)
                return None

        # The reads that do not depend on each other run together; nothing is written until all of them are back.
        items, _, origins, unfinished_by_task, _, line, self._zone, subtasks, decided = await together(
            transcript(),
            self.refresh_group(),
            together(*(inputs.read_origin(self.db, t) for t in work.tasks)),
            together(*(self.ledger.unfinished_calls(t["id"]) for t in work.tasks)),
            mcp_ready(),
            attention(),
            self.db.setting("schedules.default_timezone"),
            inputs.subtask_rows(self.db, work.tasks),
            approvals.untold(self.db, [t["id"] for t in work.tasks]),
        )
        work.fresh = True

        async def add(role: str, content: dict) -> None:
            items.append(await self.ledger.append(work.session, role, content))

        if core:
            await core.note_voice(items, add)
            if line:
                await add("system", {"text": line})
        seen = {i["content"].get("message_id") for i in items}
        ids = [o.message["id"] for o in origins if o.message]
        # D-ER: "added" means no segment of the session holds the message; a segment rollover re-adds an old one.
        # `items` hold all of the session while it is in its first segment.
        first = work.segment is not None and work.segment["seq"] == 0
        held = seen if first else await inputs.held_in_session(self.db, work.session, ids)
        seen_events = {i["content"].get("event_id") for i in items}
        for event, message, devices, sender in origins:
            if event:
                if core:
                    core.saw_event(work, event)
                if event["id"] not in seen_events:
                    await add("user", {"text": inputs.event_text(event), "event_id": event["id"]})
            if not message:
                continue
            work.origins.append(message)
            if message["id"] not in seen:
                if message["id"] not in held:
                    work.added_origins.add(message["id"])
                text = inputs.message_text(self.id, message, devices, sender)
                await add("user", {"text": text, "message_id": message["id"]})
        work.thread = work.origins[0]["thread_id"] if work.origins else None
        await inputs.add_subtasks(self.db, self.id, work.tasks, subtasks, items, add)
        unfinished = [c for calls in unfinished_by_task for c in calls]
        if note := await inputs.unfinished_note(self.db, work.tasks, unfinished, items):
            await add("system", {"text": note})
        if unfinished:  # whether their effect happened is not known: no later run may count them as running
            await self.ledger.mark_unknown([c["id"] for c in unfinished], work.run)
        if self.mcp:
            conv.sync_tools()
        await approvals.run_decided(self, conv, work, decided)  # the owner's decisions since the last run

    def device_job(self, coro) -> asyncio.Task:
        """A device task (or its late note) outside every run: kept until it ends, its failure logged."""
        job = asyncio.create_task(coro)
        self._device_jobs.add(job)

        def ended(j: asyncio.Task) -> None:
            self._device_jobs.discard(j)
            if not j.cancelled() and (e := j.exception()) is not None:
                log.error("a device task failed", exc_info=e)

        job.add_done_callback(ended)
        return job

    async def extra_turn(self, conv: ConversationContext, work: RunState, note: str) -> None:
        """One more turn after a note from Clark: the run ended without what the task needs."""
        await self.ledger.append(work.session, "system", {"text": note})
        await self._turns(conv, work)

    async def _turns(self, conv: ConversationContext, work: RunState) -> None:
        once = OncePerRun()  # with no reset time (D-AA) or no usable key the chain exhausts again and again
        while True:
            try:
                if not await self._turn_replacing(conv, work):
                    return
            except ChainExhausted as e:
                await once.failed(
                    lambda e=e: self._report(
                        f"{titles(work.tasks)} stays open: {e}. "
                        "It continues once a model can answer; this is reported once per run."
                    )
                )
                conv.waiting = True  # waiting for a limit to reset is not a hang: the task keeps beating
                try:
                    await self.chain.until_ready(e.earliest_reset, e.refused)
                finally:
                    conv.waiting = False

    async def _turn_replacing(self, conv: ConversationContext, work: RunState) -> bool:
        """`_turn`; when the provider refuses the prompt's size the segment is replaced and the turn tried again.
        A new segment the provider refuses too is replaced again with fewer turns carried, down to none: the turn in
        progress always goes with it. Past that the refusal fails the run."""
        for keep in (*range(segments.CONTEXT_KEEP_TURNS, -1, -1), None):
            try:
                return await self._turn(conv, work)
            except ContextFull:
                if keep is None:
                    raise
                log.warning("the model refused the prompt's size: starting a new segment keeping %d turns", keep)
                await self._replace(conv, work, keep)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _replace(self, conv: ConversationContext, work: RunState, keep: int) -> None:
        """Ends the current segment: the summary, a fresh memory bundle, the last `keep` turns and the turn in progress
        carried into the next. The conversation's chain session ends too, so claude_sdk connects again and takes the
        new segment's replay."""
        await self._transcript(work)  # what the turn stored since the last read is part of the segment
        pin = {i for t in work.tasks for i in (t["origin_message_id"], t["origin_event_id"]) if i}
        pin |= {t["id"] for t in work.tasks}  # a child's own "Subtask from" item (I3)
        for t in work.tasks:  # and a parent's items for its children's results
            pin |= {c["id"] for c in await self.db.select("tasks", parent_id=t["id"])}
        assert work.items is not None and work.segment is not None
        await segments.replace(
            self.db,
            self.chain,
            work.session,
            work.segment,
            work.items,
            self._system(),
            self.agent,
            keep,
            pin,
            conv,
            self._zone,
        )
        work.items, work.fresh, work.last_input = None, False, 0  # the next turn reads the new segment
        await conv.chain.aclose()

    def _system(self) -> str:
        system = self.agent.get("system_prompt") or ""
        for note in (self._group_note, CORE_MARKERS if self.core else ""):
            system = f"{system}\n\n{note}" if system and note else system or note
        return system

    async def refresh_group(self) -> None:
        """Read at each run: an edit shows."""
        self._group_note = await group_note(self.db, self.agent)

    async def _turn(self, conv: ConversationContext, work: RunState) -> bool:
        """One model turn; True when it ended interrupted by a limit and the next turn continues it."""
        core = self.core_run
        if work.fresh:  # the run's first turn: no second read
            work.fresh = False
        else:
            await self._transcript(work)
        assert work.items is not None and work.segment is not None
        items, work.last_input = work.items, 0
        transcript = segments.replay(work.segment, items, segments.window_chars(self.chain), self._zone)
        work.turn = _turn_task(work, items)
        system = self._system()
        if core:
            core.turn_start(work)
        interrupted = False
        conv.sync_tools()
        try:
            async with aclosing(conv.chain.stream(system, transcript, conv.tools, conv)) as deltas:
                async for delta in deltas:
                    if isinstance(delta, TextDelta):
                        work.buf += delta.text
                        work.text += delta.text
                        if core:
                            await core.text(work, delta.text)
                    elif isinstance(delta, ThinkingDelta):  # stored only; never labelled or shown
                        work.add_thinking(delta)
                    elif isinstance(delta, TurnEnd):
                        interrupted = delta.interrupted
        except (ChainExhausted, ContextFull):
            interrupted = True  # the continuation waits (for the limits, or the new segment): the span stays open
            raise
        finally:  # also on cancel: what was already said stays said and recorded
            conv.live.clear()  # a tool cancelled with its turn (a voice cut) never reports an end: it no longer runs
            try:
                if core:
                    await core.turn_end(work, interrupted)
                await self.flush(work)
            except Exception:
                if not (task := asyncio.current_task()) or not task.cancelling():
                    raise
                log.exception("storing the text of a cancelled turn failed")  # the cancel is the outcome
        size = segments.window(self.chain.pair)
        if size and not (interrupted or work.closed) and work.last_input >= segments.CONTEXT_REPLACE_RATIO * size:
            try:
                await self._replace(conv, work, segments.CONTEXT_KEEP_TURNS)
            except Exception:
                # The answer is out and stands: a failed summary (limits, no finished text) is tried again at the end of
                # a later turn, never turned into a "cut off" turn or a failed run (I1).
                log.exception("replacing the segment after a finished turn failed; it is tried again later")
        return interrupted

    async def flush(self, work: RunState) -> None:
        """Stores the buffered thinking, then the buffered text: providers expect a turn's thinking first."""
        items = [("thinking", block) for block in work.thinking] + (
            [("assistant", {"text": work.buf})] if work.buf else []
        )
        base = len(work.text) - len(work.buf)  # where the text stored here starts in `text`
        work.thinking, work.buf = [], ""
        core = self.core_run

        async def store() -> None:
            for role, content in items:
                item = await self.ledger.append(work.session, role, content)
                if role == "assistant" and core:
                    await core.spans.link(core_state(work), base, item["id"])

        if items:  # shielded: a cancel landing here must not lose an item, and the buffers are already empty
            stored = asyncio.ensure_future(store())
            if core:
                core.storing = stored  # a voice cut waits for it
            await asyncio.shield(stored)

    async def close(self, work: RunState, state: Literal["done", "failed"], result: dict) -> None:
        if work.closed:
            return
        work.closed = True  # set first: a second close during the delivery must not deliver twice
        try:
            # Shielded: a cancel (estop, shutdown) must not cut between the result and the close.
            await asyncio.shield(self._deliver_and_close(work, state, result))
        except LeaseLost:
            work.closed = False
            log.warning("lost tasks %s to the stall sweep", ", ".join(t["id"] for t in work.tasks))
            self.wake()  # the provider may turn this into a tool result: the wake ends the run at once
            raise
        except Exception:  # not delivered, so not closed: a retried close retries, the end-of-run one parks
            work.closed = False
            raise

    async def _deliver_and_close(self, work: RunState, state: Literal["done", "failed"], result: dict) -> None:
        """The result goes to whoever asked, then the tasks close; Core's own answer is already in the chat."""
        to_close = work.tasks
        if not self.core:
            to_close = await reports.deliver(self.db, self.ledger, self._report, work, state, result)
        for task in to_close:
            await self.ledger.close(task["id"], state, result, work.run)
        self._drop([t["id"] for t in work.tasks])  # closed now; until here a failure leaves them open and beating
        if not self.core:
            ended = {"state": "ended", "ended_at": datetime.now(UTC).isoformat()}
            await self.db.update("sessions", ended, id=work.session)

    # --- messages and reports

    async def send(self, to: str, body: str, thread: str | None) -> ToolResult:
        agents = await self.db.select("agents", slug=to)
        if not agents:
            return failure(f"Not sent: there is no agent {to!r}.", "not_found", effect_state="none")
        row = {"from_agent": self.id, "to_agent": agents[0]["id"], "body": body}  # kind 'message': routed
        if thread:
            row["thread_id"] = thread
        try:
            sent = await self.db.insert("messages", row)
        except APIError as e:  # no route, among others: the sender learns why
            return failure(f"Not sent: {e.message}", "refused", effect_state="none")
        if sent["thread_id"] in self._thread_counts:
            self._thread_counts[sent["thread_id"]] += 1
        if not agents[0]["enabled"]:
            return ToolResult(
                f"Sent, but {to} is switched off and reads it only when the owner turns it on.",
                effect_state="completed",
            )
        return ToolResult(f"Sent as message {sent['id']}.", effect_state="completed")

    async def _report(self, body: str, to_core: bool = False) -> None:
        """An error report to this Agent's superior over the hidden route (D-R, D-GH); Core's own become owner-visible
        report rows. A failed write raises: the caller keeps its task open, never closes it with the report
        lost."""
        if self.core:
            await self.db.insert("messages", {"from_agent": self.id, "body": body, "label": "report"})
            return
        to = (await self.db.core())["id"] if to_core else await self.db.superior(self.id)
        await self.db.insert("messages", {"from_agent": self.id, "to_agent": to, "body": body, "kind": "error"})


def _turn_task(work: RunState, items: list[dict]) -> dict:
    """The task of the newest input in the transcript (each task is tracked by the message or event that
    opened it); the run's first task when no input is one of its tasks' (a subtask has none)."""
    origin = {t.get("origin_message_id") or t.get("origin_event_id"): t for t in work.tasks}
    for item in reversed(items):
        key = item["content"].get("message_id") or item["content"].get("event_id")
        if item["role"] == "user" and key and key in origin:
            return origin[key]
    return work.tasks[0]
