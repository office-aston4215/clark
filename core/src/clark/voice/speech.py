"""One conversation's speech: each sentence of Core's spans, in order, as a cloud `Say` or as local
TTS frames, paced to real time. Its two tasks run apart from Core's receive loop, so a `CoreStop` is read while a
sentence is made."""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from clark.protocol.contracts import BinaryFrame, Say, SayLocal
from clark.voice.heard import Span
from clark.voice.local_tts import LocalTts
from clark.voice.turns import Turns

log = logging.getLogger(__name__)

TTS_LEAD_MS = 400  # local TTS frames go at most this far ahead of real time, so a `Stop` is not queued behind them


class Speaker:
    """Runs from the conversation's open until `close`. `send` reaches the conversation's device, `live` says whether a
    span is still spoken (not cut, its conversation open), `settled` hears that a sentence without sound is done."""

    def __init__(
        self,
        local_tts: LocalTts | None,
        turns: Turns,
        *,
        send: Callable[[BaseModel | bytes], Awaitable[None]],
        live: Callable[[Span], bool],
        settled: Callable[[], None],
    ):
        self.local_tts, self.turns, self.send, self.live, self.settled = local_tts, turns, send, live, settled
        self.seq = 0  # sentences so far
        self.making: asyncio.Queue = asyncio.Queue()  # sentences waiting for `_make`, in order
        self.outbox: asyncio.Queue = asyncio.Queue()  # their messages and frames waiting for `_send_paced`, in order
        self.monotonic, self.sleep = time.monotonic, asyncio.sleep  # the sender's pace (tests put fakes in)
        self.tasks = [asyncio.create_task(self._make()), asyncio.create_task(self._send_paced())]

    def close(self) -> None:
        """The maker ends, then the sender; what they hold belongs to no open span: dropped."""
        self.making.put_nowait(None)

    def say(self, span: Span, sentence: str, voice: str | None) -> None:
        """The span's next sentence, in the local TTS voice `voice`, or by the device (None)."""
        start = span.text.find(sentence, max(span.sentences.values(), default=(0, 0))[1])
        seq, self.seq = self.seq, self.seq + 1
        span.sentences[seq] = (start, start + len(sentence))
        self.turns.mark(span.reply_to, "first_sentence")
        self.making.put_nowait((span, seq, sentence, voice))

    async def _make(self) -> None:
        """Each sentence in order, to the sender. Nothing for a span cut or no longer spoken; None ends it and then the
        sender."""
        while (item := await self.making.get()) is not None:
            span, seq, sentence, voice = item
            try:
                if self.live(span):
                    await self._speech(span, seq, sentence, voice)
                    self.settled()
            except Exception:
                log.exception("voice: making a sentence failed")
            finally:
                self.making.task_done()
        self.outbox.put_nowait(None)

    async def _speech(self, span: Span, seq: int, sentence: str, voice: str | None) -> None:
        message_id = uuid.UUID(span.message_id)
        if not (voice and self.local_tts):
            self.outbox.put_nowait((span, Say(seq=seq, message_id=message_id, text=sentence), 0))
            return
        try:
            rate, frames = await self.local_tts.speak(sentence, voice)
        except Exception:  # the sentence is not said; Clark is not waited on for it
            log.exception("local TTS failed on a sentence")
            span.settled.add(seq)
            return
        if not frames:  # no sound in it ("^^"): nothing could be heard, and the device never holds it
            span.settled.add(seq)
            span.heard[seq] = len(sentence)
            return
        if not self.live(span):  # cut, or its conversation closed, while it was made
            return
        self.outbox.put_nowait((span, SayLocal(seq=seq, message_id=message_id, text=sentence, sample_rate=rate), 0))
        for pcm in frames:
            self.outbox.put_nowait((span, BinaryFrame.pack(BinaryFrame.TTS, seq, pcm), len(pcm) / 2 / rate))

    async def _send_paced(self) -> None:
        """`_speech`'s messages in order, each local TTS frame (its seconds of sound) at most TTS_LEAD_MS ahead of real
        time. One of a span cut or no longer spoken is dropped; None ends it (the close)."""
        plays_until = 0.0  # when the sound sent so far ends, on `self.monotonic`
        while (item := await self.outbox.get()) is not None:
            span, message, seconds = item
            try:
                if seconds and self.live(span):
                    now = self.monotonic()
                    plays_until = max(plays_until, now)
                    if (wait := plays_until - now - TTS_LEAD_MS / 1000) > 0:
                        await self.sleep(wait)
                if self.live(span):  # again: a cut may have come during the wait
                    plays_until += seconds
                    await self.send(message)
                    if not isinstance(message, SayLocal):
                        self.turns.mark(span.reply_to, "first_audio_sent")
            except Exception:
                log.exception("voice: sending a sentence failed")
            finally:
                self.outbox.task_done()
