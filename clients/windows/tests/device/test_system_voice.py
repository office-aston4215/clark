"""The `system` provider (Windows speech) with a fake synthesizer and a fake recognizer: no sound, no microphone."""

import asyncio
import io
import wave
from datetime import timedelta
from typing import Any

import numpy as np
import pytest
from winrt.windows.media.speechrecognition import SpeechRecognitionResultStatus

from clark.device import system_voice
from clark.device.cloud import ProviderError
from clark.device.vad import RATE
from clark.protocol.contracts import ProviderEntry

TIMEOUT = SpeechRecognitionResultStatus.TIMEOUT_EXCEEDED

TEXT = "안녕하세요. 클라크입니다."


def wav(rate: int, seconds: float = 0.5) -> bytes:
    samples = (np.sin(np.arange(int(rate * seconds)) / 20) * 8000).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return out.getvalue()


def tts(rate: int, cues=(), voices=None):
    asked: list[tuple[str, str | None]] = []

    async def synthesize(text, voice):
        asked.append((text, voice))
        return wav(rate), list(cues)

    t = system_voice.SystemTts(ProviderEntry(provider="system", voice=voices), synthesize)
    return t, asked


async def said(t) -> list:
    return [c async for c in t.say(0, TEXT)]


async def test_wav_parsed_and_resampled():
    t, asked = tts(24000)
    (chunk,) = await said(t)
    assert len(chunk.pcm) == RATE // 2 * 2  # 0.5 s at the player's rate, s16le
    assert asked == [(TEXT, None)]
    t, _ = tts(RATE)  # already at the rate: the samples pass through
    (chunk,) = await said(t)
    assert chunk.pcm == wav(RATE)[44:]


async def test_word_boundaries_become_timings():
    cues = [(timedelta(milliseconds=100), 4), (timedelta(milliseconds=1826), 9)]  # the cue's last character, inclusive
    t, asked = tts(RATE, cues, voices="Microsoft Heami")
    (chunk,) = await said(t)
    assert chunk.timings == [(100, 5), (1826, 10)]  # (ms, characters heard)
    assert asked == [(TEXT, "Microsoft Heami")]


async def test_timings_never_pass_the_sentence():
    t, _ = tts(RATE, [(timedelta(0), 500)])
    (chunk,) = await said(t)
    assert chunk.timings == [(0, len(TEXT))]


async def test_cancel_stops_yielding():
    cut: list[system_voice.SystemTts] = []

    async def synthesize(text, voice):
        cut[0].cancel()  # the owner cut in while it was being made
        return wav(RATE), []

    t = system_voice.SystemTts(ProviderEntry(provider="system"), synthesize)
    cut.append(t)
    assert await said(t) == []  # a cut sentence is never said


async def test_not_wav_is_a_provider_error():
    async def synthesize(text, voice):
        return b"not a wav", []

    t = system_voice.SystemTts(ProviderEntry(provider="system"), synthesize)
    with pytest.raises(ProviderError):
        await said(t)


class Session:
    def __init__(self):
        self.started = self.stopped = False
        self.handlers: dict[str, Any] = {}

    async def start_async(self):
        self.started = True

    async def stop_async(self):
        self.stopped = True

    def add_result_generated(self, h):
        self.handlers["result"] = h

    def add_completed(self, h):
        self.handlers["completed"] = h


class Recognizer:
    def __init__(self):
        self.continuous_recognition_session = Session()
        self.hypothesis: Any = None
        self.closed = False

    async def compile_constraints_async(self):
        return type("R", (), {"status": system_voice.SUCCESS})()

    def add_hypothesis_generated(self, h):
        self.hypothesis = h

    def close(self):
        self.closed = True


class Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


async def test_stt_events_reach_the_callbacks():
    rec, events = Recognizer(), []
    stt = system_voice.SystemStt(
        ProviderEntry(provider="system"),
        lambda t: events.append(("partial", t)),
        lambda t: events.append(("final", t)),
        lambda e: events.append(("failed", str(e))),
        lambda: rec,
    )
    assert (stt.name, stt.single_use) == ("system", False)
    await stt.start(None)
    assert rec.continuous_recognition_session.started
    rec.hypothesis(rec, Args(hypothesis=Args(text="불")))
    rec.continuous_recognition_session.handlers["result"](None, Args(result=Args(text="불 좀 켜 줘.")))
    rec.continuous_recognition_session.handlers["result"](None, Args(result=Args(text="")))  # nothing was said
    rec.continuous_recognition_session.handlers["completed"](None, Args(status=system_voice.SUCCESS))  # our own stop
    rec.continuous_recognition_session.handlers["completed"](None, Args(status=TIMEOUT))
    for _ in range(5):
        await asyncio.sleep(0)
    assert events == [("partial", "불"), ("final", "불 좀 켜 줘."), ("failed", "TIMEOUT_EXCEEDED")]
    stt.feed(b"\0\0")  # a no-op: the recognizer listens to the microphone itself
    await stt.close()
    assert rec.continuous_recognition_session.stopped and rec.closed


async def test_stt_starts_once_and_again_after_a_close():
    made = []

    def make():
        made.append(Recognizer())
        return made[-1]

    stt = system_voice.SystemStt(ProviderEntry(provider="system"), print, print, print, make)
    await stt.start(None)
    await stt.start(None)
    assert len(made) == 1
    await stt.close()
    assert made[0].closed
    await stt.start(None)
    assert len(made) == 2 and made[1].continuous_recognition_session.started


async def test_stt_without_a_compiled_grammar_fails_to_start():
    rec: Any = Recognizer()

    async def compile_constraints_async():
        return type("R", (), {"status": TIMEOUT})()

    rec.compile_constraints_async = compile_constraints_async
    stt = system_voice.SystemStt(ProviderEntry(provider="system"), print, print, print, lambda: rec)
    with pytest.raises(ProviderError, match="TIMEOUT_EXCEEDED"):
        await stt.start(None)
    assert not rec.continuous_recognition_session.started
    assert rec.closed  # a start that failed leaves no recognizer open


VOICES = [
    Args(display_name="Microsoft David", language="en-US"),
    Args(display_name="Microsoft Heami", language="ko-KR"),
    Args(display_name="Microsoft Zira", language="en-US"),
]


def test_no_voice_named_picks_the_first_korean_one():
    assert system_voice.pick_voice(VOICES, None).display_name == "Microsoft Heami"  # not Windows' default voice
    assert system_voice.pick_voice(VOICES, "Microsoft Zira").display_name == "Microsoft Zira"  # a named one is kept


def test_no_korean_voice_is_a_provider_error():
    with pytest.raises(ProviderError, match="Install a Korean voice: Settings > Time & language > Speech."):
        system_voice.pick_voice(VOICES[::2], None)
    with pytest.raises(ProviderError, match="not installed"):
        system_voice.pick_voice(VOICES, "Nobody")


async def test_a_start_that_is_refused_says_where_to_look():
    rec: Any = Recognizer()

    async def refuse():
        raise OSError("access denied")

    rec.continuous_recognition_session.start_async = refuse
    stt = system_voice.SystemStt(ProviderEntry(provider="system"), print, print, print, lambda: rec)
    with pytest.raises(ProviderError, match="Privacy"):
        await stt.start(None)
    assert rec.closed
