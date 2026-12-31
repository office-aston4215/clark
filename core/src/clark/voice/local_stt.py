"""Local STT: Silero VAD on the microphone audio, Smart Turn when a pause is long enough, then
whisper-large-v3-turbo int8 on the whole utterance through OpenVINO on the device setting `compute` assigns to `stt`.
VAD and Smart Turn run on the CPU through ONNX Runtime. Setup fetches the models into data/runtime/voice-models
(not data/models, which the llama-server router reads as model candidates)."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from clark.device.vad import (
    MODELS_DIR,
    RATE,
    VAD,
    VAD_THRESHOLD,
    VAD_WINDOW,
    Vad,
    has_word,
    onnx_session,
)
from clark.kernel import compute
from clark.protocol.device import LOCAL_PAUSE_MS, PRE_SPEECH_MS

CACHE_DIR = MODELS_DIR / "compile-cache"  # GPU compiles once, not on every start
WHISPER = "whisper-large-v3-turbo-int8"
SMART_TURN = "smart-turn-v3.2-int8.onnx"

TURN_STOP_MS = 3000  # a pause Smart Turn called unfinished ends the turn anyway after this (Pipecat's stop_secs)
# Smart Turn is asked again this often while a pause it called unfinished goes on: an ending it misread (a question's
# rising tone) is caught at the next ask, not at TURN_STOP_MS (the voice bench's 3 s finals, D-DV).
RECHECK_MS = 300
# Whisper starts this far into a pause, before Smart Turn has called it the end (LiveKit's preemptive generation, one
# step earlier in the chain): speech that goes on drops that text, and the next pause decodes the whole again.
EARLY_DECODE_MS = 96  # three VAD windows
TURN_SECONDS = 8  # Smart Turn reads the last 8 s, padded at the start


# The events of `LocalStt.feed`.


@dataclass
class Onset:
    """Speech started (Silero VAD)."""


@dataclass
class Word:
    """A partial decode with at least one word, while Clark speaks: the owner is talking over Clark."""


@dataclass
class Final:
    """The owner's turn ended (Smart Turn): the whole utterance's text; `marks` as in `Utterance.marks`. Empty text:
    the speech held no word (a cough), so the owner stopped speaking and nothing is stored."""

    text: str
    marks: dict[str, int]


def model_path(name: str) -> Path:
    path = MODELS_DIR / name
    if not path.exists():
        raise compute.ModelsMissing(path)
    return path


def _mel_filters(bins: int = 201, mels: int = 80) -> np.ndarray:
    """Whisper's mel filter bank (Slaney scale and norm, 0-8 kHz) as transformers builds it: (mels, bins)."""
    step = 27 / np.log(6.4)

    def to_mel(hz):
        return np.where(hz < 1000, 3 * hz / 200, 15 + np.log(np.maximum(hz, 1e-10) / 1000) * step)

    def to_hz(mel):
        return np.where(mel < 15, 200 * mel / 3, 1000 * np.exp((mel - 15) / step))

    edges = to_hz(np.linspace(to_mel(np.array(0.0)), to_mel(np.array(RATE / 2)), mels + 2))
    fft = np.linspace(0, RATE / 2, bins)
    slopes = edges[None, :] - fft[:, None]
    gaps = np.diff(edges)
    tri = np.maximum(0, np.minimum(-slopes[:, :-2] / gaps[:-1], slopes[:, 2:] / gaps[1:]))
    return (tri * (2 / (edges[2:] - edges[:-2]))).T


MEL = _mel_filters()


def _features(audio: np.ndarray) -> np.ndarray:
    """Smart Turn's input as its inference.py makes it (WhisperFeatureExtractor(chunk_length=8), do_normalize): the last
    8 s padded at the start, normalized to zero mean and unit variance, Whisper's log-mel: (1, 80, 800)."""
    n = TURN_SECONDS * RATE
    x = audio[-n:].astype(np.float64)
    x = np.pad(x, (n - len(x), 0))
    x = (x - x.mean()) / np.sqrt(x.var() + 1e-7)
    padded = np.pad(x, 200, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, 400)[::160] * np.hanning(401)[:-1]
    power = np.abs(np.fft.rfft(frames, n=400)) ** 2
    log = np.log10(np.maximum(MEL @ power.T, 1e-10))[:, :-1]
    log = np.maximum(log, log.max() - 8)
    return ((log + 4) / 4).astype(np.float32)[None]


class _SmartTurn:
    def __init__(self):
        self._session = onnx_session(model_path(SMART_TURN))

    def complete(self, audio: np.ndarray) -> bool:
        (prob,) = self._session.run(None, {"input_features": _features(audio)})
        return float(np.asarray(prob).reshape(-1)[0]) > 0.5


def _cpu_models() -> tuple[Vad, _SmartTurn]:
    turn = _SmartTurn()
    turn.complete(np.zeros(RATE, dtype=np.float32))  # its first run is slow: at load, not on the first turn
    return Vad(model_path(VAD)), turn


class _Whisper:
    def __init__(self, device: str):
        import openvino_genai as g  # here: only `voice` loads it

        props = {} if device == "CPU" else {"CACHE_DIR": str(CACHE_DIR)}
        self._pipe = g.WhisperPipeline(model_path(WHISPER), device, **props)
        self.text(np.zeros(RATE, dtype=np.float32))  # the first inference is slow: at load, not on the first turn

    def text(self, audio: np.ndarray) -> str:
        return str(self._pipe.generate(audio.tolist(), language="<|ko|>", task="transcribe")).strip()


class LocalStt:
    """One microphone stream (the open conversation's device). Whisper loads at `voice` start on its
    assigned device and again when `voice` sees setting `compute` change (`compute.Loaded`, watched)."""

    def __init__(self, db, load=_Whisper):
        self.db, self._load = db, load
        # `Voice` sets it; called once per pause, when its silence first reaches LOCAL_PAUSE_MS (before Smart Turn).
        self.on_pause: Callable[[], None] | None = None
        self._whisper = compute.Loaded("stt", watched=True)
        self._vad: Vad | None = None
        self._turn: _SmartTurn | None = None
        self._early: asyncio.Task[str] | None = None  # the decode of the pause going on now (`_window`)
        self._feeding = asyncio.Lock()  # one feed at a time: a feed's state lives across its awaits
        self._reset_pending = False  # reset() came while a feed ran; that feed applies it
        self._new_utterance()

    def _drop_early(self) -> None:
        if self._early is not None:
            self._early.cancel()  # not started yet: never runs; running: its thread ends first (`compute.Loaded`)
            self._early = None

    def _new_utterance(self) -> None:
        self._drop_early()
        self._audio = np.zeros(0, dtype=np.float32)  # the utterance from PRE_SPEECH_MS before its onset
        self._open = False
        self._silence_ms = 0.0
        self._end_at = 0  # sample of the utterance where the current pause began
        self._end_time = 0.0  # perf_counter at that moment
        self._check_at = LOCAL_PAUSE_MS  # the pause's length at which Smart Turn is asked next
        self._next_partial = 0.0  # perf_counter before which no partial decode starts

    def reset(self) -> None:
        """Forgets the utterance in progress and the VAD's state (a conversation opened or closed). A feed running now
        applies it when it returns, and returns no events."""
        if self._feeding.locked():
            self._reset_pending = True
        else:
            self._clear()

    def _clear(self) -> None:
        self._reset_pending = False
        self._new_utterance()
        if self._vad is not None:
            self._vad.reset()

    async def load(self) -> None:
        if self._vad is None:
            self._vad, self._turn = await asyncio.to_thread(_cpu_models)
        await self._whisper.load(self.db, self._load)

    async def _text(self, audio: np.ndarray) -> str:
        return await self._whisper.run(self.db, self._load, "text", audio)

    async def feed(self, frame: bytes, clark_speaking: bool) -> list[Onset | Word | Final]:
        if self._vad is None:
            await self.load()
        vad = self._vad
        assert vad is not None  # loaded above
        async with self._feeding:
            events: list[Onset | Word | Final] = []
            for window in vad.windows(frame):
                events += await self._window(window, clark_speaking)
                if self._reset_pending:
                    break  # the rest of the frame goes with the reset
            if self._reset_pending:
                self._clear()
                return []
            return events

    async def _window(self, window: np.ndarray, clark_speaking: bool) -> list[Onset | Word | Final]:
        ms = VAD_WINDOW * 1000 / RATE
        vad, turn = self._vad, self._turn
        assert vad is not None and turn is not None  # `feed` loaded them
        speech = vad.prob(window) >= VAD_THRESHOLD
        self._audio = np.concatenate([self._audio, window])
        events: list[Onset | Word | Final] = []
        if not self._open:
            if not speech:
                self._audio = self._audio[-PRE_SPEECH_MS * RATE // 1000 :]
                return events
            self._open = True
            self._next_partial = time.perf_counter() + LOCAL_PAUSE_MS / 1000
            events.append(Onset())
        if speech:
            self._silence_ms, self._check_at = 0.0, LOCAL_PAUSE_MS
            self._drop_early()  # the pause was no end
        else:
            if self._silence_ms == 0:
                self._end_at, self._end_time = len(self._audio) - len(window), time.perf_counter()
            self._silence_ms += ms
            if (
                self._early is None and self._silence_ms >= EARLY_DECODE_MS
            ):  # whichever ask ends the turn, this is its text
                self._early = asyncio.create_task(
                    self._text(self._audio[: self._end_at + EARLY_DECODE_MS * RATE // 1000])
                )
            if self._silence_ms >= self._check_at:
                if self._check_at == LOCAL_PAUSE_MS and self.on_pause is not None:  # the first ask of this pause
                    self.on_pause()
                self._check_at = self._silence_ms + RECHECK_MS
                if await asyncio.to_thread(turn.complete, self._audio):
                    return events + await self._final()
            if self._silence_ms >= TURN_STOP_MS:
                return events + await self._final()
        if clark_speaking and time.perf_counter() >= self._next_partial:
            # paced by the wall clock from the end of the last decode, so a backlog of frames drains instead of
            # starting a decode per LOCAL_PAUSE_MS of audio
            text = await self._text(self._audio)
            self._next_partial = time.perf_counter() + LOCAL_PAUSE_MS / 1000
            if has_word(text):
                events.append(Word())
        return events

    async def _final(self) -> list[Final]:
        """Whisper's text (`_early`) of the utterance up to EARLY_DECODE_MS into its pause; an utterance with no word (a
        cough) gives a Final with empty text: the owner stopped speaking, and nothing is stored."""
        early, end = self._early, self._end_time
        assert early is not None, "started before the pause's first ask"
        self._early = None  # kept from `_new_utterance`, which drops one
        self._new_utterance()
        text = await early
        return [Final(text if has_word(text) else "", {"final": round((time.perf_counter() - end) * 1000)})]
