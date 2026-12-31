"""The `system` voice provider: Windows' own speech. No token, no network, no credit.

STT: `Windows.Media.SpeechRecognition.SpeechRecognizer` in continuous mode on the default microphone (opened by
Windows itself, outside Clark's echo-cancelled capture: `feed` does nothing, and `docs/environment.md` says to use
earphones if Clark hears itself). TTS: `SpeechSynthesizer.synthesize_text_to_stream_async` with word-boundary metadata,
the WAV it returns parsed and resampled to the player's rate. Both have the interface of the cloud clients (`cloud.py`).

Checked on this PC (2026-12-12; winrt-Windows.* 4!10.0.28000.2957, winrt-runtime 4.2.1; pywinrt docs on Context7):
- async methods are awaited directly; events are `add_<event>(handler)` with a handler `(sender, args)` called on a
  WinRT thread (so `loop.call_soon_threadsafe`); the speech cues' type `SpeechCue` lives in `winrt.windows.media.core`
  (reached with `cue.as_(SpeechCue)`) and its `end_position_in_input` is the last character, inclusive.
- `SpeechRecognizer(Language("ko-KR"))` raises OSError ("The requested language is not supported") when no Korean
  recognizer is installed; `continuous_recognition_session.auto_stop_silence_timeout` is 0 (never) by default.
"""

import asyncio
import contextlib
import io
import logging
import wave
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import numpy as np
from winrt.windows.globalization import Language
from winrt.windows.media.core import SpeechCue
from winrt.windows.media.speechrecognition import SpeechRecognitionResultStatus, SpeechRecognizer
from winrt.windows.media.speechsynthesis import SpeechSynthesizer
from winrt.windows.storage.streams import DataReader

from clark.device import cloud
from clark.device.vad import RATE
from clark.protocol.contracts import EntryToken, ProviderEntry

log = logging.getLogger("clark.device")

LANGUAGE = "ko-KR"
SUCCESS = SpeechRecognitionResultStatus.SUCCESS
NO_KOREAN = "Install the Korean speech language: Settings > Time & language > Speech."
NO_VOICE = "Install a Korean voice: Settings > Time & language > Speech."
REFUSED = "The speech recognizer could not start ({}): check Settings > Privacy & security > Microphone and Speech."

# (text, voice display name or None) -> (WAV bytes, [(cue start, cue's last character, inclusive)])
Synthesize = Callable[[str, str | None], Awaitable[tuple[bytes, list[tuple[timedelta, int]]]]]


def pick_voice(voices, name: str | None):
    """The voice named, else the first installed one speaking LANGUAGE (never Windows' default voice, which may not)."""
    found = [v for v in voices if (v.display_name == name if name else v.language.lower() == LANGUAGE.lower())]
    if not found:
        raise cloud.ProviderError(f"voice {name!r} is not installed" if name else NO_VOICE)
    return found[0]


async def _synthesize(text: str, voice: str | None) -> tuple[bytes, list[tuple[timedelta, int]]]:
    synth = SpeechSynthesizer()
    try:
        synth.options.include_word_boundary_metadata = True
        synth.voice = pick_voice(SpeechSynthesizer.all_voices, voice)
        stream = await synth.synthesize_text_to_stream_async(text)
    finally:
        synth.close()
    try:
        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(stream.size)
        wav = bytes(memoryview(reader.read_buffer(stream.size)))
        cues = [
            (c.start_time, c.as_(SpeechCue).end_position_in_input or 0)
            for track in stream.timed_metadata_tracks
            for c in track.cues
        ]
    finally:
        stream.close()
    return wav, cues


def _pcm(wav: bytes) -> bytes:
    """s16le mono at RATE from a WAV; linear resampling when the voice speaks at another rate."""
    try:
        with wave.open(io.BytesIO(wav)) as w:
            rate, channels, width, frames = (
                w.getframerate(),
                w.getnchannels(),
                w.getsampwidth(),
                w.readframes(w.getnframes()),
            )
    except (wave.Error, EOFError):
        raise cloud.ProviderError("not a WAV") from None
    if channels != 1 or width != 2:
        raise cloud.ProviderError(f"unexpected audio: {channels} channels, {width * 8} bit")
    if rate == RATE:
        return frames
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32)
    at = np.linspace(0, len(samples) - 1, round(len(samples) * RATE / rate)) if len(samples) else np.empty(0)
    return np.interp(at, np.arange(len(samples)), samples).round().astype("<i2").tobytes()


class SystemTts:
    def __init__(self, entry: ProviderEntry, synthesize: Synthesize = _synthesize):
        self.entry, self._synthesize = entry, synthesize
        self.name = "system"
        self.single_use = False
        self._cuts = 0

    async def start(self, token: EntryToken | None) -> None:
        pass  # nothing to open

    def renew(self, token: EntryToken) -> None:
        pass

    async def say(self, seq: int, text: str) -> AsyncIterator[cloud.Chunk]:
        cuts = self._cuts
        try:
            wav, cues = await self._synthesize(text, self.entry.voice)
        except cloud.ProviderError:
            raise
        except Exception as e:  # noqa: BLE001 - never an OS error's text; the device goes to the next entry
            raise cloud.ProviderError(type(e).__name__) from None
        if self._cuts != cuts:  # cut while it was being made
            return
        timings = [(round(start.total_seconds() * 1000), min(end + 1, len(text))) for start, end in cues]
        yield cloud.Chunk(_pcm(wav), timings)

    def cancel(self) -> None:
        self._cuts += 1

    async def close(self) -> None:
        self.cancel()


def _recognizer() -> Any:
    try:
        return SpeechRecognizer(Language(LANGUAGE))
    except OSError:
        raise cloud.ProviderError(NO_KOREAN) from None


class SystemStt:
    def __init__(
        self,
        entry: ProviderEntry,
        on_partial: Callable[[str], None],
        on_final: Callable[[str], None],
        on_failed: Callable[[cloud.ProviderError], None],
        recognizer: Callable[[], Any] = _recognizer,
    ):
        self.entry, self.on_partial, self.on_final, self.on_failed = entry, on_partial, on_final, on_failed
        self.name = "system"
        self.single_use = False
        self._make = recognizer
        self._recognizer: Any = None

    async def start(self, token: EntryToken | None) -> None:
        if self._recognizer is not None:  # listening already (an unmute after a quick second press)
            return
        loop = asyncio.get_running_loop()
        rec = self._recognizer = self._make()
        session = rec.continuous_recognition_session
        # WinRT calls these on its own threads.
        rec.add_hypothesis_generated(lambda _, e: loop.call_soon_threadsafe(self.on_partial, e.hypothesis.text))
        session.add_result_generated(
            lambda _, e: e.result.text and loop.call_soon_threadsafe(self.on_final, e.result.text)
        )
        session.add_completed(
            lambda _, e: (
                e.status != SUCCESS and loop.call_soon_threadsafe(self.on_failed, cloud.ProviderError(e.status.name))
            )
        )
        try:
            compiled = await rec.compile_constraints_async()
            if compiled.status != SUCCESS:
                raise cloud.ProviderError(compiled.status.name)
            await session.start_async()
        except cloud.ProviderError:
            await self.close()
            raise
        except OSError as e:  # e.g. the microphone's privacy setting refuses it
            await self.close()
            raise cloud.ProviderError(REFUSED.format(type(e).__name__)) from None

    def feed(self, pcm: bytes) -> None:
        pass  # the recognizer listens to the default microphone itself (ruling 12)

    def renew(self, token: EntryToken) -> None:
        pass

    async def close(self) -> None:
        rec, self._recognizer = self._recognizer, None
        if rec is None:
            return
        try:
            with contextlib.suppress(Exception):  # stopping a session that already ended raises
                await rec.continuous_recognition_session.stop_async()
        finally:  # also when the conversation's end cancels a mute here: the microphone is let go
            rec.close()
