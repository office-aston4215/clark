"""What Clark says in the open conversation: Core's spans, split into sentences for the
conversation's `Speaker`, what the owner heard of them, the cut at the owner's first word, and the `unheard` mark of a
span that was not wholly heard. Whether a span is spoken here at all is `Voice._place`'s question."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from pydantic import BaseModel

from clark.protocol.contracts import Heard, Stop
from clark.protocol.voice_link import CoreSpan, VoiceCut, VoiceStop
from clark.voice.conversation import Conversations
from clark.voice.heard import Span, mark_unheard
from clark.voice.local_tts import LocalTts
from clark.voice.speech import Speaker
from clark.voice.turns import Turns


class ClarkSpeech:
    def __init__(
        self,
        db,
        conv: Conversations,
        clock: Callable[[], datetime],
        turns: Turns,
        local_tts: LocalTts | None,
        *,
        to_device: Callable[[str, BaseModel], Awaitable[None]],
        to_core: Callable[[BaseModel], Awaitable[None]],
    ):
        self.db, self.conv, self.clock, self.turns, self.local_tts = db, conv, clock, turns, local_tts
        self.to_device, self.to_core = to_device, to_core
        self.spans: dict[str, Span] = {}  # the open conversation's spans
        self.refused: set[str] = set()  # spans not spoken (the gate refused a voice report): unheard when they end
        self.unmarked: set[str] = set()  # spans whose `unheard` update failed: tried again at every tick
        self.speaker: Speaker | None = None  # of the open conversation, or of the one that closed last

    def open(self, send: Callable[[BaseModel | bytes], Awaitable[None]]) -> None:
        self.speaker = Speaker(self.local_tts, self.turns, send=send, live=self._live, settled=self.changed)

    def close(self) -> None:
        """Every span not wholly heard and not cut by the owner is to be marked (`mark`)."""
        assert self.speaker is not None, "a conversation is open"
        self.speaker.close()
        spans, self.spans, self.turns.open = self.spans, {}, {}
        self.unmarked |= {s.message_id for s in spans.values() if not s.cut and not s.wholly_heard()}

    async def mark(self) -> None:
        """A failed update is kept for the next call."""
        await mark_unheard(self.db, self.unmarked)

    def _live(self, span: Span) -> bool:
        return not span.cut and self.spans.get(span.message_id) is span

    def sounding(self) -> set[str]:
        """The spans Clark may still be heard saying."""
        return {s.message_id for s in self.spans.values() if s.sounding()}

    def speaking(self) -> bool:
        return any(s.sounding() for s in self.spans.values())

    def changed(self) -> None:
        self.conv.clark_speaking(self.speaking(), self.clock())

    def start(self, message_id: str, reply_to: str | None) -> None:
        """A span placed in the open conversation."""
        self.spans[message_id] = Span(message_id, reply_to)

    async def piece(self, piece: CoreSpan, voice: str | None) -> None:
        """The span's next text, its sentences said in the local TTS voice `voice`, or by the device (None)."""
        message_id = str(piece.message_id)
        if message_id in self.refused:
            if piece.end:
                self.refused.discard(message_id)
                self.unmarked.add(message_id)
                await self.mark()
            return
        span = self.spans.get(message_id)
        if span is None or span.cut:
            return  # not spoken: its conversation closed meanwhile, the owner cut it, or `voice` restarted
        span.text += piece.text
        sentences = span.splitter.feed(piece.text)
        if piece.end:
            sentences += span.splitter.close()
            span.ended = True
        assert self.speaker is not None, "a span is held only in an open conversation"
        for sentence in sentences:
            self.speaker.say(span, sentence, voice)
        self.changed()

    def heard(self, message: Heard) -> None:
        span = self.spans.get(str(message.message_id))
        if span is None or not span.played(message):
            return
        if message.first_sound_ms is not None:
            self.turns.mark(span.reply_to, "first_sound", message.first_sound_ms, message.tts)
        self.changed()

    async def cut_in(self, stop_core: bool = True) -> None:
        """The owner's first word while Clark speaks: stop the sound and Core, cut each span at what was heard. Whether
        the owner is speaking comes from the onset and its end (`SpeechStarted`/`SpeechEnded`, local `Onset`/`Final`),
        never from a word, which may arrive after the end. `stop_core` False: Core stopped itself for a typed message
        (`CoreStop`), and a `VoiceStop` would hold its next run for spoken words."""
        playing = [s for s in self.spans.values() if not s.cut and not s.wholly_heard()]
        current = self.conv.current
        if not playing or current is None:
            return
        await self.to_device(current[1], Stop())
        if stop_core:
            await self.to_core(VoiceStop())
        for s in playing:
            s.cut = True
            await self.to_core(VoiceCut(message_id=uuid.UUID(s.message_id), heard=s.heard_chars()))
        self.changed()

    async def core_lost(self) -> None:
        """Core's link is gone: no span end or turn end will come over it. A started span not ended (and not cut) and
        a refused one count unheard now; Core's turn counts as over, so the silence clock runs. (Core itself marks a
        span whose start or end it could not send.) An id whose update fails stays in `refused` for the next drop."""
        for s in [s for s in self.spans.values() if not s.ended and not s.cut]:
            del self.spans[s.message_id]
            self.refused.add(s.message_id)
        self.conv.core_running(False, self.clock())
        self.changed()
        await mark_unheard(self.db, self.refused)
