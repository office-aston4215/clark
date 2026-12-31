"""Pre-listen (voice latency 3-A): the Copilot key held opens the microphone at once, keeping up to PRE_LISTEN_MS of
frames in memory and sending nothing. The `TalkStart` that follows takes that microphone over with the kept frames;
with none within PRE_LISTEN_MS, a dropped link or a lost microphone, it closes and the frames are gone. The Android
app keeps the same rules."""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from clark.protocol.contracts import FRAME_MS
from clark.protocol.device import PRE_LISTEN_MS

log = logging.getLogger("clark.device")


@dataclass
class _Listen:
    """The microphone opened before a `TalkStart`; `on_frame` and `on_lost` are the conversation's that took it over."""

    frames: deque[bytes] = field(default_factory=lambda: deque(maxlen=PRE_LISTEN_MS // FRAME_MS))
    on_frame: Callable[[bytes], None] | None = None
    on_lost: Callable[[], None] | None = None
    timeout: asyncio.TimerHandle | None = None


class PreListen:
    """`mic`: `start(on_frame, on_lost)` / `stop()`, its callbacks on the event loop."""

    def __init__(self, mic):
        self.mic = mic
        self.listening: _Listen | None = None

    def start(self) -> None:
        """On the event loop; a no-op while one runs."""
        if self.listening is not None:
            return
        listen = _Listen()

        def frame(pcm: bytes) -> None:
            if listen.on_frame is not None:
                listen.on_frame(pcm)
            elif self.listening is listen:
                listen.frames.append(pcm)

        def lost() -> None:
            if listen.on_lost is not None:
                listen.on_lost()
            elif self.listening is listen:
                self.drop("the microphone was taken away")

        try:
            self.mic.start(frame, lost)
        except Exception:
            log.exception("the microphone did not open at the Copilot key")
            return
        self.listening = listen
        listen.timeout = asyncio.get_running_loop().call_later(
            PRE_LISTEN_MS / 1000, lambda: self.listening is listen and self.drop("no conversation came")
        )

    def take(self, on_frame: Callable[[bytes], None], on_lost: Callable[[], None]) -> deque[bytes] | None:
        """A conversation takes the open microphone over: the kept frames, or None when none is open."""
        listen, self.listening = self.listening, None
        if listen is None:
            return None
        if listen.timeout is not None:
            listen.timeout.cancel()
        listen.on_frame, listen.on_lost = on_frame, on_lost
        return listen.frames

    def drop(self, why: str = "dropped") -> None:
        """No conversation came: the microphone closes and the kept audio is gone."""
        listen, self.listening = self.listening, None
        if listen is not None:
            if listen.timeout is not None:
                listen.timeout.cancel()
            self.mic.stop()
            log.info("pre-listen dropped: %s", why)
