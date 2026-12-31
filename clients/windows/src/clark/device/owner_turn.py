"""The owner's turn on the microphone: Silero's onset and end (LOCAL_PAUSE_MS of silence), and the audio kept for an STT
provider taking over: the current utterance since its onset with PRE_SPEECH_MS before it, at most UTTERANCE_KEEP_MS."""

from collections import deque
from collections.abc import Callable
from typing import Literal

from clark.device.vad import RATE
from clark.protocol.contracts import FRAME_MS
from clark.protocol.device import LOCAL_PAUSE_MS, PRE_SPEECH_MS, UTTERANCE_KEEP_MS

BYTES_PER_MS = RATE * 2 // 1000  # the microphone: 16 kHz s16le mono


class OwnerTurn:
    """One conversation's. `vad`: `speech(pcm)`; `clock`: monotonic seconds."""

    def __init__(self, vad, clock: Callable[[], float]):
        self.vad, self.clock = vad, clock
        self.speaking = False  # VAD: from onset to LOCAL_PAUSE_MS of silence
        self.silence_ms = 0
        self.word = False  # a word was recognized since the onset
        self.pre: deque[bytes] = deque(maxlen=PRE_SPEECH_MS // FRAME_MS)
        self.utterance: deque[bytes] | None = None  # the audio since the onset, until the final text
        self.last_speech = 0.0

    def frame(self, pcm: bytes, keep: bool) -> Literal["onset", "pause"] | None:
        """`keep`: the utterance is kept (cloud STT; `voice` has what local STT was sent)."""
        change = None
        if self.vad.speech(pcm):
            self.last_speech, self.silence_ms = self.clock(), 0
            if not self.speaking:
                self.speaking, self.word, change = True, False, "onset"
                if self.utterance is None and keep:
                    self.utterance = deque(self.pre, UTTERANCE_KEEP_MS // FRAME_MS)
        elif self.speaking:
            self.silence_ms += len(pcm) // BYTES_PER_MS
            if self.silence_ms >= LOCAL_PAUSE_MS:
                self.speaking, change = False, "pause"
        if self.utterance is not None:
            self.utterance.append(pcm)
        else:
            self.pre.append(pcm)
        return change

    def final(self) -> None:
        """The provider has the text: the kept audio is done with."""
        self.utterance = None
        self.pre.clear()
