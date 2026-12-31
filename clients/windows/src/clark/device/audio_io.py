"""The microphone and the speaker for voice conversations: WASAPI in shared mode through sounddevice (PortAudio), both
streams tagged with the Communications audio category, so Windows runs the endpoint's communications processing
(acoustic echo cancellation where the endpoint or Windows provides it) on the capture.

Chosen over the Voice Capture DSP (CLSID_CWMAudioAEC, a DMO driven through COM by hand): the category is the
documented way an app asks for the communications mode ("Audio Signal Processing Modes", Microsoft Learn), and
PortAudio sets it with IAudioClient2::SetClientProperties when the stream opens (pa_win_wasapi.c). Whether the
endpoint really cancels the echo is what `python -m clark.voice.checks echo` measures on each computer.

The stream callbacks run on PortAudio's thread; every callback of ours is handed to `post` (the event loop's
`call_soon_threadsafe`).
"""

import logging
import threading
from collections import deque
from collections.abc import Callable

import sounddevice as sd

from clark.device.cloud import RATE
from clark.protocol.contracts import FRAME_MS

log = logging.getLogger("clark.device")


def communications() -> sd.WasapiSettings:
    """WASAPI settings with the Communications category; auto_convert lets a 16 kHz stream meet the mixer's rate."""
    settings = sd.WasapiSettings(auto_convert=True)
    # ponytail: sounddevice 0.5.6 has no argument for the category, but its PaWasapiStreamInfo (PortAudio 19.7's,
    # which the bundled DLL accepts) has the field; set it there. Use the argument if sounddevice adds one.
    settings._streaminfo.streamCategory = sd._lib.eAudioCategoryCommunications  # pyright: ignore[reportAttributeAccessIssue] - ctypes field the stubs do not list
    return settings


def _wasapi() -> dict:
    return next(api for api in sd.query_hostapis() if api["name"] == "Windows WASAPI")


class Mic:
    """16 kHz s16le mono in FRAME_MS frames from the default WASAPI capture endpoint."""

    def __init__(self, post: Callable[..., object]):
        self.post = post
        self._stream: sd.RawInputStream | None = None

    def start(self, on_frame: Callable[[bytes], None], on_lost: Callable[[], None]) -> None:
        self.stop()

        def callback(indata, frames, time, status) -> None:
            self.post(on_frame, bytes(indata))

        def finished() -> None:  # PortAudio ends the stream when the endpoint goes away, and at close
            self.post(lost)

        def lost() -> None:  # on the event loop: only this stream while it is the open one
            if self._stream is stream:
                self._stream = None
                on_lost()

        stream = self._stream = sd.RawInputStream(
            samplerate=RATE,
            blocksize=RATE * FRAME_MS // 1000,
            channels=1,
            dtype="int16",
            device=_wasapi()["default_input_device"],
            extra_settings=communications(),
            callback=callback,
            finished_callback=finished,
        )
        stream.start()

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()


class Player:
    """Plays queued (seq, rate, pcm) pieces in order on the default WASAPI render endpoint and reports, per piece
    handed to the device, `on_position(seq, samples of seq played since it was queued, drained)`. The stream opens
    with the first piece and at a new sample rate, and closes at `stop` (a Communications stream lowers other sounds
    while it is open, as a call does).
    """

    def __init__(self, post: Callable[..., object]):
        self.post = post
        self.on_position: Callable[[int, int, bool], object] | None = None
        self._lock = threading.Lock()
        self._queue: deque[list] = deque()  # [seq, rate, pcm, offset]
        self._played: dict[int, int] = {}
        self._stream: sd.RawOutputStream | None = None
        self._rate = 0

    def add(self, seq: int, rate: int, pcm: bytes) -> None:
        with self._lock:
            self._queue.append([seq, rate, pcm, 0])
            self._played.setdefault(seq, 0)
        if self._stream is None or rate != self._rate and len(self._queue) == 1:
            self._open(rate)

    def clear(self) -> None:
        with self._lock:
            self._queue.clear()
            self._played.clear()

    def stop(self) -> None:
        self.clear()
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def _open(self, rate: int) -> None:
        if self._stream is not None and rate == self._rate:
            return  # a switch asked for again by a later callback
        if self._stream is not None:
            self._stream.close()
        self._rate = rate
        self._stream = sd.RawOutputStream(
            samplerate=rate,
            blocksize=rate * FRAME_MS // 1000,
            channels=1,
            dtype="int16",
            device=_wasapi()["default_output_device"],
            extra_settings=communications(),
            callback=self._callback,
        )
        self._stream.start()

    def _callback(self, outdata, frames, time, status) -> None:
        # ponytail: positions count audio handed to WASAPI, ahead of the sound by the output latency (tens of ms);
        # subtract `time.outputBufferDacTime - time.currentTime` if Heard must be exact.
        need, out, reports, switch = len(outdata), bytearray(), {}, None
        with self._lock:
            while len(out) < need and self._queue:
                piece = self._queue[0]
                seq, rate, pcm, offset = piece
                if rate != self._rate:
                    switch = rate
                    break
                take = pcm[offset : offset + need - len(out)]
                out += take
                piece[3] += len(take)
                self._played[seq] = self._played.get(seq, 0) + len(take) // 2
                reports[seq] = self._played[seq]
                if piece[3] >= len(pcm):
                    self._queue.popleft()
            drained = not self._queue
        outdata[: len(out)] = out
        outdata[len(out) :] = bytes(need - len(out))
        last = next(reversed(reports), None)
        for seq, samples in reports.items():
            self.post(self.on_position, seq, samples, drained and seq == last)
        if switch is not None:
            self.post(self._open, switch)
