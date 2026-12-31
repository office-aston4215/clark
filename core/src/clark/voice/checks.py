"""Owner-run checks of the voice path on real hardware and real providers: `python -m clark.voice.checks echo`
and `cloud`. Neither runs in the tests: one plays sound and opens the microphone, the other spends provider credit."""

import argparse
import asyncio
import sys
import time
from pathlib import Path

import numpy as np

from clark.device import audio_io, cloud, vad
from clark.device import voice as device_voice
from clark.device.vad import RATE, VAD_THRESHOLD, VAD_WINDOW, has_word
from clark.protocol.contracts import FRAME_MS

# About 10 s of Supertonic speech, said by the speaker while the microphone listens.
ECHO_TEXT = [
    "안녕하세요, 저는 클라크입니다.",
    "오늘 오후 세 시에 회의가 있고, 저녁에는 비가 올 예정입니다.",
    "필요한 일이 있으면 언제든지 말씀해 주세요.",
]
ECHO_SECONDS = 10
SPEECH = Path(__file__).with_name("speech-ko-16k.pcm")  # Supertonic, "불 좀 켜 줘."
CHECK_SECONDS = 30  # a check's own bound on waiting for a provider (not a cap on any work)
ECHO_TAIL_SECONDS = 0.5  # the echo check listens this long after the speaker ran dry


def _speech_seconds(silero, pcm: bytes) -> float:
    silero.reset()
    return sum(silero.prob(w) >= VAD_THRESHOLD for w in silero.windows(pcm)) * VAD_WINDOW / RATE


async def _play_and_capture(rate: int, pcm: bytes) -> bytes:
    loop = asyncio.get_running_loop()
    captured: list[bytes] = []
    done = asyncio.Event()
    mic, player = audio_io.Mic(loop.call_soon_threadsafe), audio_io.Player(loop.call_soon_threadsafe)
    player.on_position = lambda seq, samples, drained: drained and done.set()
    mic.start(captured.append, lambda: print("The microphone went away."))
    try:
        player.add(0, rate, pcm)
        await done.wait()
        await asyncio.sleep(ECHO_TAIL_SECONDS)  # the tail of the echo
    finally:
        mic.stop()
        player.stop()
    return b"".join(captured)


def echo_check() -> int:
    """Plays ECHO_SECONDS of Supertonic speech on the default speaker through the Communications streams while
    capturing, then runs the local STT path on the capture: Silero VAD, then whisper on what VAD calls speech. Pass:
    no word recognized (the echo canceller removed Clark's own voice). Fetches the models it runs when they are
    missing (pinned revisions and SHA-256, as setup does), so it also runs on a computer without setup."""
    from clark.common.wsl import SetupError
    from clark.voice import local_stt, local_tts
    from clark.voice.models import fetch_voice_files

    try:
        vad.fetch_model()
        fetch_voice_files([local_stt.WHISPER, local_tts.FOLDER])
    except SetupError as e:
        print(f"Failed: {e}", file=sys.stderr)
        return 1
    print("Loading Supertonic, whisper and Silero VAD on the CPU (a minute the first time)...", flush=True)
    tts, whisper = local_tts._Supertonic("CPU"), local_stt._Whisper("CPU")
    silero = vad.Vad(local_stt.model_path(vad.VAD))
    parts, rate = [], 0
    while sum(len(p) for p in parts) < ECHO_SECONDS * (rate or 1):
        for sentence in ECHO_TEXT:
            rate, wav = tts.synthesize(sentence, "F1")
            parts += [wav, np.zeros(rate // 3, dtype=np.float32)]
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2").tobytes()
    print(
        f"Playing {len(pcm) / 2 / rate:.1f} s of speech on the speaker while listening. Stay quiet; do not use "
        "earphones.",
        flush=True,
    )
    capture = asyncio.run(_play_and_capture(rate, pcm))
    audio = np.frombuffer(capture, dtype="<i2").astype(np.float32) / 32768
    print(f"Captured {len(audio) / RATE:.1f} s; peak level {np.abs(audio).max(initial=0):.3f}.")
    speech = _speech_seconds(silero, capture)
    print(f"Silero VAD: {speech:.1f} s of speech in the capture.")
    text = whisper.text(audio) if speech else ""
    print(f"Whisper on the capture: {text!r}")
    code, verdict = echo_verdict(audio, text)
    print(verdict)
    return code


def echo_verdict(audio: np.ndarray, text: str) -> tuple[int, str]:
    """A capture with no noise floor at all (digital silence) proves nothing: the microphone is muted or dead."""
    if not np.any(audio):
        return 1, (
            "FAIL: the capture is digital silence (no noise floor): the microphone is muted, off, or not the "
            "default recording device. Fix that and run the check again."
        )
    if has_word(text):
        return 1, "FAIL: words were recognized in the capture; the echo was not cancelled."
    return 0, "PASS: no word recognized in the capture, and the microphone was live."


async def _stt_round(entry, token) -> str:
    finals, failures = [], []
    got = asyncio.Event()

    def final(text):
        finals.append(text)
        if has_word(text):
            got.set()

    def failed(e):
        failures.append(e)
        got.set()

    stt = device_voice.STT[entry.provider](entry, lambda text: None, final, failed)
    await stt.start(token)
    try:
        pcm = SPEECH.read_bytes() + bytes(RATE * 2)  # a second more of silence: the end of speech
        step = RATE * 2 * FRAME_MS // 1000
        for i in range(0, len(pcm), step):  # in real time, as a microphone would
            stt.feed(pcm[i : i + step])
            await asyncio.sleep(FRAME_MS / 1000)
        await asyncio.wait_for(got.wait(), CHECK_SECONDS)
    finally:
        await stt.close()
    if failures:
        raise failures[0]
    return " ".join(finals)


async def _tts_round(entry, token) -> tuple[float, int]:
    tts = device_voice.TTS[entry.provider](entry)
    await tts.start(token)
    try:
        chunks = [c async for c in tts.say(0, "안녕하세요, 클라크입니다.")]
    finally:
        await tts.close()
    seconds = sum(len(c.pcm) for c in chunks) / 2 / RATE
    return seconds, max((chars for c in chunks for _, chars in c.timings), default=0)


async def cloud_check() -> int:
    """One short STT and TTS round per cloud entry of the `voice.stt` / `voice.tts` settings, on a token made from its
    keyring key as `voice` makes one. Prints PASS/FAIL per entry; never a token or a key."""
    from clark.common.config import Config
    from clark.kernel.db import Db
    from clark.kernel.keys import KeyStore
    from clark.voice import providers, tokens

    db = await Db.connect(Config.load(), "owner")
    failed = 0
    for kind in ("stt", "tts"):
        for i, entry in enumerate(providers.parse(await db.setting(f"voice.{kind}"))):
            if entry.provider == "local":
                continue
            label = f"voice.{kind} entry {i + 1} ({entry.provider})"
            device_entry = entry.for_device(tts=kind == "tts")
            started = time.monotonic()
            try:
                t = await tokens.mint(entry, kind, KeyStore(db))
                if kind == "stt":
                    text = await _stt_round(device_entry, t)
                    ok, result = has_word(text), f"heard {text!r}"
                else:
                    seconds, chars = await _tts_round(device_entry, t)
                    ok, result = (
                        seconds > 0 and chars > 0,
                        f"{seconds:.1f} s of audio, timings up to {chars} characters",
                    )
            except Exception as e:  # noqa: BLE001 - reported per entry; never the text of a response
                ok, result = False, str(e) if isinstance(e, cloud.ProviderError) else type(e).__name__
            print(f"{'PASS' if ok else 'FAIL'}: {label}: {result} ({time.monotonic() - started:.1f} s)", flush=True)
            failed += not ok
    print("Done." if not failed else f"{failed} entries failed.")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m clark.voice.checks")
    checks = parser.add_subparsers(dest="check", required=True)
    checks.add_parser("echo", help="play speech on the speaker while listening: is the echo cancelled?")
    checks.add_parser("cloud", help="one STT and TTS round per cloud voice entry (spends credit)")
    if parser.parse_args(argv).check == "echo":
        return echo_check()
    return asyncio.run(cloud_check())


if __name__ == "__main__":
    sys.exit(main())
