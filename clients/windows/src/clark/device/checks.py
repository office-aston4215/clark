"""Owner-run check of Windows' own speech on this computer (`python -m clark.device system-check`). Not run in the
tests: it plays sound and opens the microphone."""

import asyncio

from clark.device import audio_io, cloud
from clark.device.system_voice import NO_KOREAN, SystemStt, SystemTts
from clark.device.vad import RATE
from clark.protocol.contracts import ProviderEntry

SYSTEM_TEXT = "안녕하세요. 클라크 음성 점검입니다."  # a speech test fixture (D-DP)
SYSTEM_LISTEN_SECONDS = 10


async def _system_check() -> int:
    entry = ProviderEntry(provider="system")
    heard: list[str] = []
    failures: list[cloud.ProviderError] = []

    def final(text: str) -> None:
        heard.append(text)
        print(f"  heard: {text}", flush=True)

    stt = SystemStt(entry, lambda text: print(f"  partial: {text}", flush=True), final, failures.append)
    try:
        await stt.start(None)  # closes itself when it fails
    except cloud.ProviderError as e:
        print(NO_KOREAN if str(e) == NO_KOREAN else f"FAIL: the speech recognizer did not start: {e}")
        return 1
    tts = SystemTts(entry)
    player = audio_io.Player(asyncio.get_running_loop().call_soon_threadsafe)
    try:
        print(
            f"Speaking {SYSTEM_TEXT!r} on the speaker while listening for {SYSTEM_LISTEN_SECONDS} s. "
            "Stay quiet, or say the sentence yourself; earphones show whether Clark hears itself.",
            flush=True,
        )
        async for chunk in tts.say(0, SYSTEM_TEXT):
            player.add(0, RATE, chunk.pcm)
        await asyncio.sleep(SYSTEM_LISTEN_SECONDS)
    except cloud.ProviderError as e:
        print(f"FAIL: {e}")
        return 1
    finally:
        player.stop()
        await tts.close()
        await stt.close()
    if failures:
        print(f"FAIL: the recognizer stopped: {failures[0]}")
        return 1
    print(f"Heard: {' '.join(heard)!r}." if heard else "Heard nothing.")
    print(
        "Done. If the words above are Clark's own sentence, Clark hears itself on this speaker: use earphones with "
        "the system speech provider."
    )
    return 0


def system_check() -> int:
    """Windows' own speech on this computer: speaks a Korean sentence while the system recognizer listens on the
    default microphone, and prints what it heard. The recognizer opens the microphone outside Clark's echo-cancelled
    capture, so a sentence it hears back is the speaker echoing."""
    return asyncio.run(_system_check())
