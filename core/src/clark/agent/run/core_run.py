"""Core's side of a run: its one conversation, the voice link, the owner-message spans, the hold that waits for the
owner's words, and the warm-up of the owner's pause (D-DZ)."""

import asyncio
import logging
import time
from typing import TYPE_CHECKING
from uuid import UUID

from clark.agent import segments
from clark.agent.conversation import ConversationContext
from clark.agent.labels import LabelSplitter
from clark.agent.run.state import CoreState, RunState, core_state
from clark.agent.spans import CoreSpans
from clark.agent.voice import VoiceLink
from clark.common.text import printable
from clark.kernel.voice_gate import LADDER_SOURCE
from clark.protocol.voice_link import VOICE_PORT, CoreStop, CoreTurn, VoiceState

if TYPE_CHECKING:
    from clark.agent.run.task_run import TaskRuns

log = logging.getLogger(__name__)

VOICE_URL = f"ws://127.0.0.1:{VOICE_PORT}/core"  # the installed `voice`; tests replace it (tests/conftest.py)
CORE = "core"  # job key of Core's one conversation
# Both notes ask for the answer again: told only that the owner saw nothing, Core answers "ok" and its answer is lost.
NO_LABEL_NOTE = (
    "Your answer had no [Report] or [Conversation] marker, so the owner saw nothing. Say it again after a "
    "marker. If none of it was meant for the owner, answer only: ok"
)
UNMARKED_NOTE = (
    "Your text after the last tool call had no marker, so the owner did not see it. If it was meant for the "
    "owner, say it again after a marker. If it was internal, answer only: ok"
)
LADDER_NOTE = "Tell the owner the listed high reports by voice in [Conversation] sentences."
SUBTASK_NOTE = "A subtask closed during your turn; its result is above."
VOICE_NOTE = "Voice conversation: "
WARM_SECONDS = 10  # a warm-up's reads serve the next Core run for this long after it finished (D-DZ)
# Appended to Core's system prompt by code; the owner's prompt cannot remove it.
CORE_MARKERS = (
    "You reach the owner only through these markers. Start every message meant for the owner with one:\n"
    "[Report] - shown in the owner's chat and counted as a new report.\n"
    "[Conversation] - spoken in the open voice conversation; with none open, spoken as a voice report when the "
    "voice-report rules allow it, otherwise shown in the chat.\n"
    "Open every spoken answer with one short sentence.\n"
    "While a voice conversation is open, say one short [Conversation] sentence before a tool that takes time "
    "(memory_search takes about one second), then answer.\n"
    "[Report:high] - shown in the chat and worth a phone call: unread after a few minutes, you are asked to tell it "
    "by voice, in a conversation if one is possible, else on a call. Use it only for what the owner should hear about "
    "now.\n"
    "A report_ladder event lists high reports the owner has not read: tell them by voice as it asks.\n"
    "On a call (a report_ladder event that says the owner answered, a call_answered or call_silence event) speak "
    "first in short [Conversation] sentences; say goodbye before call_end. call_start calls the owner for something "
    "of your own; reports call by themselves. A call_declined event says the owner declined your call: leave a "
    "[Report] if it still matters.\n"
    "A talk_about event says what the owner opened this talk about (a critical alarm, a call of yours they missed): speak "
    "first, about it, in short [Conversation] sentences.\n"
    "approvals_pending lists the tool calls waiting for the owner's approval. To decide one with the owner: "
    "read its summary aloud, say what cannot be undone, ask yes or no, and call approval_decide only after a clear "
    "spoken answer; a typed answer never decides.\n"
    "[Report:critical] - only for an extreme situation that needs the owner now; it alerts every device until read.\n"
    "A marker counts at the start of your text, after a line break, or after a sentence end and a space. It holds "
    "for all sentences, line breaks and paragraphs after it, until another marker or a tool call: do not repeat it. "
    "Text without a marker is internal (thinking, tool use, messages to Agents): it stays in your record "
    "and the owner never sees it."
)

Items = tuple[str, dict, list[dict]]  # a session, its current segment and that segment's items


def cancel_once(job: asyncio.Task) -> None:
    """Cancel once: a second cancel would cut short the run storing its partial text."""
    if not job.cancelling():
        job.cancel()


class CoreRun:
    """Core is one conversation: one sessions row shared by all its tasks, and every inbox message waiting when a
    Core run starts goes into that run."""

    def __init__(self, ex: "TaskRuns"):
        self.ex = ex
        self.voice = VoiceLink(self.owner, self.stop, self.cut, self.state_changed, self.call, self.pause)
        self.spans = CoreSpans(ex.db, ex.id, ex.ledger, self.voice)
        self.conv = ConversationContext(ex, ex.chain_session())
        # The last run's session, segment and items. The next run reads only the items after them instead of the
        # whole segment (about 0.1 s on a long one, D-DV). Items change in place only by a voice cut (span_cut), which
        # clears this; a new segment or another session reads whole.
        self.items: Items | None = None
        self.gen = 0  # bumped by every voice cut: a read made before a cut is stale
        # The warm-up of the owner's last pause, its result an `items` value (or None), and its stamp: `gen` at its
        # start, time.monotonic() at its end.
        self.warm: asyncio.Task[Items | None] | None = None
        self.warm_stamp: tuple[int, float] | None = None
        self.held = False  # stopped by the owner's voice; the released tasks wait for the owner's words
        self.stopped = False  # the last wake's emergency stop
        self.stop_at: str | None = None  # the last `core_stop` stamp a wake saw (`chat.stop`)
        self.stop_job: asyncio.Task | None = None  # the run the owner's Stop cancelled: it closes, not releases
        self.storing: asyncio.Future | None = None  # the last flush's store of transcript items

    # --- one run

    def running(self, running: bool) -> None:
        self.voice.send(CoreTurn(running=running))

    def saw_event(self, work: RunState, event: dict) -> None:
        state = core_state(work)
        if event["source"] == LADDER_SOURCE and not state.ladder_event:
            state.ladder_event = event["id"]

    async def note_voice(self, items: list[dict], add) -> None:
        """D-BO: Core knows whether its [Conversation] text is spoken."""
        state = self.voice.state
        # The device sends its own name (a host or phone model name): one printable line (C-M1).
        device = printable(str(state.device_name), newlines=False)
        note = VOICE_NOTE + (f"open on {device}." if state.open else "none.")
        said = [
            i["content"]["text"]
            for i in items
            if i["role"] == "system" and i["content"].get("text", "").startswith(VOICE_NOTE)
        ]
        if note not in said[-1:]:
            await add("system", {"text": note})

    async def finish(self, conv: ConversationContext, work: RunState) -> None:
        """The run's turns ended: a ladder turn needs a spoken sentence, an answer to the owner a marker; then its
        tasks close, unless one waits for the owner or a child."""
        state = core_state(work)
        if state.ladder_event and not state.spoke:  # one reminder
            await self.ex.extra_turn(conv, work, LADDER_NOTE)
        elif not (state.labelled and not state.unmarked) and any(o["from_agent"] is None for o in work.origins):
            await self.ex.extra_turn(conv, work, UNMARKED_NOTE if state.labelled else NO_LABEL_NOTE)
        parked = await self.ex.park(work)
        if not parked and work.subtask_added:  # a child closed first: its result gets a turn before the close
            work.subtask_added = False
            await self.ex.extra_turn(conv, work, SUBTASK_NOTE)
            parked = await self.ex.park(work)
        if not parked:
            await self.ex.close(work, "done", {"answer": work.text})

    def turn_start(self, work: RunState) -> None:
        state = core_state(work)
        if state.splitter is None:
            state.splitter, state.row = LabelSplitter(), None

    async def text(self, work: RunState, text: str) -> None:
        state = core_state(work)
        if state.splitter:
            await self.spans.emit(state, state.splitter.feed(text))

    async def turn_end(self, work: RunState, interrupted: bool) -> None:
        state = core_state(work)
        if state.splitter and not interrupted:  # a continuation keeps the open label span
            splitter, state.splitter = state.splitter, None
            await self.spans.emit(state, splitter.close())
        await self.spans.write_row(state, finish=not interrupted)  # the span's end, or a pause before its continuation

    async def before_tool(self, work: RunState) -> None:
        state = core_state(work)
        if state.splitter:  # the span ends at the call: text after it needs its own marker
            splitter, state.splitter = state.splitter, LabelSplitter()
            await self.spans.emit(state, splitter.close())
        await self.spans.write_row(state, finish=True)  # the owner sees the span before a tool that may run for minutes
        state.unmarked = False  # text before a tool call is thinking aloud, not the answer

    async def run_end(self, work: RunState) -> None:
        """A limit-interrupted turn leaves its span open; a cancel or failure ends it here."""
        await self.spans.write_row(core_state(work), finish=True)

    # --- the voice link

    async def owner(self) -> None:
        """`voice` inserted a spoken owner message: read it now, without waiting for Realtime."""
        self.ex.wake()

    async def stop(self) -> None:
        """The owner started speaking: Core's run stops as on a typed interrupt, and its tasks wait for the words."""
        if job := self.ex.core_job():
            self.held = True
            self.ex.interrupt(job)

    def owner_stop(self) -> None:
        """The owner's Stop (`chat.stop`): the speech stops, Core's run ends and nothing is held. Its tasks close with
        what was said (`end_stopped`): released, they would only start the same turn again. No run: nothing changes."""
        if self.voice.state.open:
            self.voice.send(CoreStop())  # `voice` ignores it when nothing plays
        if job := self.ex.core_job():
            self.held = False
            self.stop_job = job
            cancel_once(job)

    async def end_stopped(self, work: RunState) -> None:
        """The run the owner stopped: a task waiting for an approval or a child waits on; the rest close done."""
        if not await self.ex.park(work):
            await self.ex.close(work, "done", {"answer": work.text, "stopped": True})

    async def call(self) -> None:
        """The owner answered a call: Core's run stops, but nothing is held: an event, not words, comes next."""
        self.held = False  # an answer means Core speaks first: an earlier speech onset's hold ends
        if job := self.ex.core_job():
            self.ex.interrupt(job)
        self.ex.wake()

    def state_changed(self, state: VoiceState) -> None:
        """A held run waits for the owner's words; a conversation that ended without them releases it now."""
        if self.held and not state.open:
            self.ex.wake()

    def pause(self) -> None:
        """The owner's pause started: with no Core run, no emergency stop and no warm-up going or fresh, Core
        reads now what its next run starts with. Local STT sends two pauses at once (the device's and LocalStt's): the
        second starts nothing."""
        if self.ex.core_job() or self.stopped or (self.warm and not self.warm.done()) or self.fresh(self.warm_stamp):
            return
        self.warm = self.ex.spawn(self._warm_up(self.gen))

    def fresh(self, stamp: tuple[int, float] | None) -> bool:
        """A warm-up's reads still hold: no voice cut since it started, and it ended at most WARM_SECONDS ago."""
        return bool(stamp) and stamp[0] == self.gen and time.monotonic() - stamp[1] <= WARM_SECONDS

    async def _warm_up(self, gen: int) -> Items | None:
        """The reads a Core run starts with that do not depend on the coming message, and the chain's drain of a cut
        turn. Writes nothing: with no open session or no segment yet it stops there, and the run creates them. A
        failure is only logged: the run then reads as it would have."""
        found = None
        try:
            session = await self.ex.find_session(None)
            segment = await segments.find(self.ex.db, session) if session else None
            if session and segment is not None:
                if not (self.items and self.items[0] == session):  # the whole read, the expensive one
                    items = await self.ex.db.rpc_rows("segment_items", p_session=session, p_seq=segment["seq"])
                    found = (session, segment, items)
                await self.conv.chain.prepare()
        except Exception:
            log.exception("Core's warm-up failed; the next run reads as it would have")
            found = None
        self.warm_stamp = (gen, time.monotonic())  # not when cancelled: the next pause warms again
        return found

    async def warmed(self) -> None:
        """A Core run waits for a warm-up still going, and takes its transcript read when it is fresh. Used once: the
        owner's next pause warms again (the run may leave a cut turn to drain)."""
        if (warm := self.warm) is None:
            return
        try:
            await asyncio.wait({warm})
        except asyncio.CancelledError:
            # The run was stopped (a stall sweep, an interrupt): a hung drain goes with it, as it did inside `stream`.
            # A cancelled drain leaves the cut turn to drain, so the next `stream` drains it.
            warm.cancel()
            self.warm = self.warm_stamp = None
            raise
        stamp, self.warm, self.warm_stamp = self.warm_stamp, None, None
        if not warm.cancelled() and (found := warm.result()) and self.fresh(stamp):
            self.items = found

    async def cut(self, message_id: UUID, heard: int) -> None:
        """The owner heard span row `message_id` only up to `heard` characters: the row, and the same text in Core's
        transcript, keep only that; a note tells Core, whose provider may keep its own session."""
        row_id, db = str(message_id), self.ex.db
        work = self.conv.work
        if isinstance(work, CoreState) and work.row and work.row["id"] == row_id:
            await self.stop()  # the span is still being written: the turn stops with it
            if work.inserting:
                await asyncio.wait({work.inserting})  # its start went out before its row existed
        if (job := self.ex.core_job()) and job.cancelling():
            await asyncio.wait({job})  # a stopped run first stores what it said: the cut applies to that
        if self.storing:
            await asyncio.wait({self.storing})  # text a flush took from `buf` is in its item before the cut looks
        rows = await db.select("messages", id=row_id)
        if not (rows and rows[0]["label"] == "conversation" and rows[0]["from_agent"] == self.ex.id):
            log.warning("voice cut of %s ignored: not one of Core's [Conversation] rows", row_id)
            return
        if rows[0]["cut"]:
            return  # already cut: its note is in the transcript
        body = rows[0]["body"]
        heard = max(0, min(heard, len(body)))
        work = self.conv.work
        assert work is None or isinstance(work, CoreState)
        start = work.spans.get(row_id) if work else None
        base = len(work.text) - len(work.buf) if work else 0  # where the unstored text starts in `text`
        if work and start is not None and start >= base:  # still in the running turn's buffer
            # Store the complete generated text first. A failed cut RPC leaves a retryable full span,
            # never a shortened transcript paired with an uncut message.
            await self.ex.flush(work)
            session = work.session
        else:
            session = await self.ex.session(None)
        self.forget()
        try:
            await db.rpc("span_cut", p_id=row_id, p_heard=heard, p_session=session, p_trimmed=False)
        finally:
            self.forget()  # a warm-up that read during the RPC saw the uncut item: drop it, failed RPC or not
        if work and start is not None:
            a, b = start + heard, start + len(body)
            base = len(work.text) - len(work.buf)
            work.text = work.text[:a] + work.text[b:]
            if a >= base:
                work.buf = work.buf[: a - base] + work.buf[b - base :]
            work.spans = {k: v - (b - a) if v >= b else v for k, v in work.spans.items()}

    def forget(self) -> None:
        """The cut edits an item in place: the next run reads the segment whole, and no warm-up read before it is
        used (D-DZ)."""
        self.items = None
        self.gen += 1
