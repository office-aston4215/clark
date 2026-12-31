"""Core's owner-message spans: the rows a labelled span streams into and what `voice` speaks of them; the cut is
`CoreRun.cut`."""

import asyncio
import time
from uuid import uuid4

from clark.agent.labels import ROW_LABEL, Span
from clark.agent.ledger import Ledger
from clark.agent.run.state import CoreState
from clark.agent.voice import VoiceLink
from clark.kernel.db import Db
from clark.protocol.voice_link import CoreSpan

# What the `span_cut` database function writes; kept here as the text the tests hold it to.
CUT_NOTE = "The owner heard your last spoken answer only up to: «{heard}». The rest was never said."
CUT_MARK = " (cut off)"  # owner-facing: appended to a cut span's body in the chat
STREAM_WRITE_SECONDS = 0.25  # Core's streamed span text is written at most this often, and at the span's end


class CoreSpans:
    def __init__(self, db: Db, agent_id: str, ledger: Ledger, voice: VoiceLink):
        self.db, self.id, self.ledger, self.voice = db, agent_id, ledger, voice
        self.unspoken: set[str] = set()  # span rows whose start `voice` did not get; unheard when they end

    async def emit(self, work: CoreState, spans: list[Span]) -> None:
        """Each labelled span is one owner message row, its text appended as it streams."""
        for span in spans:
            if span.label is None:
                work.unmarked = work.unmarked or bool(span.text.strip())
                continue
            work.labelled, work.unmarked = True, False
            if work.row and (not span.start or self._continues(work, work.row, span)):
                work.row["body"] += span.text
                work.unwritten = True
                self.speak(work, span.text, start=False)  # every delta at once; the row is batched below
                if time.monotonic() - work.written >= STREAM_WRITE_SECONDS:
                    await self.write_row(work)
            else:
                await self.write_row(work, finish=True)  # the previous span ends here: its row gets all of its text
                work.written = time.monotonic()
                row = {
                    "id": str(uuid4()),
                    "from_agent": self.id,
                    "to_agent": None,
                    "body": span.text,
                    "label": ROW_LABEL[span.label][0],
                    "streaming": True,
                }
                if ROW_LABEL[span.label][1]:
                    row["priority"] = ROW_LABEL[span.label][1]
                if work.thread:
                    row["thread_id"] = work.thread
                if work.ladder_event:
                    row["ladder_event"] = work.ladder_event
                work.spoke = work.spoke or row["label"] == "conversation"
                work.row, work.sent, work.seq = row, len(span.text), 0
                work.spans[row["id"]] = len(work.text) - span.back  # where a cut finds the span's text
                self.speak(work, span.text, start=True)  # at once, while the row is inserted
                work.inserting = insert = asyncio.ensure_future(self.db.insert("messages", row))
                try:
                    try:  # later pieces and the span's end write to the row: they wait for it
                        await asyncio.shield(insert)
                    except asyncio.CancelledError:
                        await insert
                        raise
                except Exception:  # the start already went to `voice`: its end goes too, or the talk stays open
                    self.speak(work, "", start=False, end=True)
                    work.row = work.inserting = None
                    raise

    def _continues(self, work: CoreState, row: dict, span: Span) -> bool:
        """Core repeated the marker of the message it is in: the message goes on (D-FI). The repeated marker leaves the
        transcript, so the body stays one piece of the stored item and a voice cut still finds it."""
        begin, base = work.spans[row["id"]], len(work.text) - len(work.buf)  # text before `base` is stored already
        if not span.label or (row["label"], row.get("priority")) != ROW_LABEL[span.label] or begin < base:
            return False
        end, start = begin + len(row["body"]), len(work.text) - span.back
        work.text = work.text[:end] + work.text[start:]
        work.buf = work.buf[: end - base] + work.buf[start - base :]
        return True

    async def write_row(self, work: CoreState, finish: bool = False) -> None:
        """Writes the streamed text of the current span's row when some of it is not stored yet: only the text added
        since the last write, as a `message_spans` row. `finish` ends the span: span_finish joins the deltas
        into the body and clears `streaming` in one transaction, so a finished row always holds all of its text."""
        if not (work.row and (work.unwritten or finish)):
            return
        if work.inserting:  # a tool's start may come while the row's insert runs (claude_sdk runs hooks apart)
            await asyncio.shield(work.inserting)
        body, row_id = work.row["body"], work.row["id"]
        work.unwritten, work.written = False, time.monotonic()
        if len(body) > work.sent:
            # The same seq again after a cancelled write: the upsert replaces it with the longer delta, none doubled.
            delta = {"message_id": row_id, "seq": work.seq + 1, "text": body[work.sent :]}
            await asyncio.shield(self.db.upsert("message_spans", delta))  # a cancel must not cut a write in half
            work.seq, work.sent = work.seq + 1, len(body)
        if finish:
            lost_start = row_id in self.unspoken
            await asyncio.shield(self.db.rpc("span_finish", p_id=row_id, p_unheard=lost_start))
            # after the write: a failed or cancelled one is retried by the run's end
            self.unspoken.discard(row_id)
            if self.speak(work, "", start=False, end=True) and not lost_start:  # `voice` never ends it
                # A span the owner cut is not unheard (as in `voice`): one filtered update, so a cut can't slip in.
                await asyncio.shield(
                    self.db.update("message_delivery", {"unheard": True}, message_id=row_id, cut=False)
                )
            work.row = None

    def speak(self, work: CoreState, text: str, start: bool, end: bool = False) -> bool:
        """A piece of the current [Conversation] span to `voice` (dropped while it is not connected). True when
        the piece was dropped, or the link was opened again since the span's start (the start, or what was queued, was
        lost with the old link), and the span would have been spoken there: a report, or an answer to spoken
        words (an answer to a typed message is read in the chat, D-BO). Such a span is unheard: a lost start is
        remembered for the span's finishing write, a lost end is marked by `write_row`."""
        if not (work.row and work.row["label"] == "conversation"):
            return False
        owner = [o for o in work.origins if o["from_agent"] is None]
        reply = max(owner, key=lambda o: o["created_at"]) if owner else None
        if start:
            work.generation = self.voice.generation
        sent = (
            self.voice.send(
                CoreSpan(
                    message_id=work.row["id"], reply_to=reply["id"] if reply else None, text=text, start=start, end=end
                )
            )
            and self.voice.generation == work.generation
        )
        lost = not sent and (reply is None or bool(reply.get("spoken")))
        if start and lost:
            self.unspoken.add(work.row["id"])
        return lost

    async def link(self, work: CoreState, base: int, item_id: int) -> None:
        """A flush stored the text from `base` on as assistant item `item_id`: the span rows that began there point to
        it, so a cut edits that item and no other."""
        for row_id, start in list(work.spans.items()):
            if start >= base:
                if work.row and work.row["id"] == row_id and work.inserting and not work.inserting.done():
                    continue  # ponytail: a row still being inserted is not linked (waiting here can deadlock a cut)
                await self.db.update("message_content", {"item_id": item_id, "item_offset": start - base}, id=row_id)
