"""Clark's sentences on the speaker: each one's audio handed to the player in order, paused and
resumed from its start, and what the owner heard of it told to `voice`: the characters whose timings have played
(`Heard`); a sentence wholly played has `chars` None. A Supertonic sentence has no timings: whole when its frames have
played and the player ran dry. Every sentence ends with one `settled` Heard, also one dropped unsaid, so `voice` never
waits on it. The first `Heard` after an utterance carries `first_sound_ms`, measured from the device's last VAD
speech."""

from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import BaseModel

from clark.device.vad import RATE
from clark.protocol.contracts import Heard, Say, SayLocal


@dataclass
class Sentence:
    message_id: UUID
    rate: int
    local: bool
    pcm: bytearray = field(default_factory=bytearray)
    timings: list[tuple[int, int]] = field(default_factory=list)
    complete: bool = False  # all of its audio is here
    played: int = 0  # samples played since it last (re)started
    failed: bool = False  # its provider failed after some of it played: only that part is ever said
    fed: int = 0  # bytes handed to the player since it last (re)started
    heard: int = 0  # characters reported
    tts: str | None = None  # the provider that played it
    speaking: object = None  # the provider last asked to say it
    reopened: bool = False  # a provider closed for idleness was opened again for it: not a second time
    text: str = ""

    def chars(self) -> int:
        """Characters heard so far."""
        ms = self.played * 1000 // self.rate
        return max(self.heard, max((c for at, c in self.timings if at <= ms), default=0))


class Playback:
    """`player`: `add(seq, rate, pcm)`, `clear()`; its positions come in through `position`. `level(pcm)`: the sound
    that plays now, for the overlay. `clock`: monotonic seconds."""

    def __init__(
        self,
        player,
        send: Callable[[BaseModel], bool],
        clock: Callable[[], float],
        level: Callable[[bytes | bytearray], None],
    ):
        self.player, self.send, self.clock, self.level = player, send, clock, level
        self.reset()

    def reset(self) -> None:
        """Nothing of the conversation is left; the player is the caller's to stop."""
        self.sentences: dict[int, Sentence] = {}
        self.paused = False
        self.speaking = False  # Clark's audio is being played now
        self.said: str | None = None  # the sentence that played last in this conversation
        self.speech_end: float | None = None  # the owner's last utterance's end, until Clark's first sound

    def add(self, message: Say | SayLocal) -> None:
        if isinstance(message, SayLocal):
            for s in self.sentences.values():
                s.complete = True  # every earlier sentence's frames came before this announcement
            sentence = Sentence(message.message_id, message.sample_rate, local=True, tts="local", text=message.text)
        else:
            sentence = Sentence(message.message_id, RATE, local=False, text=message.text)
        self.sentences[message.seq] = sentence

    def local_frame(self, seq: int, pcm: bytes | memoryview) -> None:
        sentence = self.sentences.get(seq)
        if sentence is not None and sentence.local:
            sentence.pcm += pcm
            self.pump()

    def pump(self) -> None:
        """Hands the player every sentence's new audio in order, up to the first one still arriving."""
        if self.paused:
            return
        for seq in sorted(self.sentences):
            s = self.sentences[seq]
            if s.complete and s.played * 2 >= len(s.pcm):  # all played (or nothing to say)
                self._finish(seq, s, None)
                continue
            if s.fed < len(s.pcm):
                self.player.add(seq, s.rate, bytes(s.pcm[s.fed :]))
                s.fed = len(s.pcm)
            if not s.complete:
                break

    def pause(self) -> None:
        self.player.clear()
        self.paused, self.speaking = True, False
        for s in self.sentences.values():
            s.fed = s.played = 0  # resumed from each sentence's start

    def resume(self) -> None:
        self.paused = False
        self.pump()

    def stop(self) -> None:
        """The owner cut in: nothing more of it is said."""
        self.player.clear()
        self.sentences.clear()
        self.paused = self.speaking = False

    def provider_failed(self, provider: object) -> None:
        """A sentence it was saying that partly played is complete with that part, whether or not the closed provider
        ever ends it."""
        for s in self.sentences.values():
            if s.speaking is provider and s.fed and not s.complete:
                s.failed = s.complete = True

    def position(self, seq: int, samples: int, drained: bool) -> None:
        """The player's report: `samples` of sentence `seq` have played; `drained`: it ran dry."""
        s = self.sentences.get(seq)
        if drained:
            self.speaking = False
        elif s is not None and not self.paused:
            self.speaking, self.said = True, s.text or self.said
            self.level(s.pcm[s.played * 2 : samples * 2])  # what played since the last report
        if s is None:
            return
        first = None
        if self.speech_end is not None:
            first, self.speech_end = round((self.clock() - self.speech_end) * 1000), None
        s.played = samples
        if samples * 2 >= len(s.pcm) and (s.complete or (s.local and drained)):
            self._finish(seq, s, first)
            return
        chars = s.chars()
        if chars > s.heard or first is not None:
            s.heard = max(s.heard, chars)
            self.send(Heard(message_id=s.message_id, seq=seq, chars=s.heard, first_sound_ms=first, tts=s.tts))

    def _finish(self, seq: int, s: Sentence, first: int | None) -> None:
        """A sentence played to its end, or dropped: its last Heard, `settled`. Whole (`chars` None) unless
        a failure cut it short or it was never said (then the characters heard, so `voice` keeps the rest unheard)."""
        del self.sentences[seq]
        chars = s.chars() if s.failed else None
        self.send(Heard(message_id=s.message_id, seq=seq, chars=chars, first_sound_ms=first, tts=s.tts, settled=True))
