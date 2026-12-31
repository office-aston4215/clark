"""Owner-run measurement: would cloud TTS called from `voice` and streamed over the device
link reach the owner's ear sooner or later than the same provider called on the device, as now?

    uv run --no-sync python -m clark.voice.latency [--runs 10] [--since 2026-12-14]

It changes nothing. Two parts, read side by side:
1. From this computer: each cloud TTS provider with a usable key (the key pool, as `voice` mints tokens) is asked for
   SENTENCES, and the time from the request to its first audio chunk is taken. One token and one socket per provider,
   opened before the first sentence, as `voice` would keep one.
2. From `voice_turns` (the owner's real conversations since `--since`): for turns whose sound the device made from a
   cloud provider, `first_sound - first_audio_sent` (the `Say` sent to the device to its first sound: the device-side
   path today); for turns spoken by the local TTS, the same difference, which is the link and the device's playback
   start for frames `voice` sends (the part a `voice`-side cloud path would add after the provider's first chunk).

Estimated first sound of the `voice`-side path = this computer's first chunk + the link and playback start.
"""

import argparse
import asyncio
import math
import time

from clark.common.config import Config
from clark.device.cloud import AzureTts, ElevenLabsTts
from clark.kernel.db import Db
from clark.kernel.keys import KeyStore
from clark.voice import tokens
from clark.voice.providers import VoiceEntry

SENTENCES = (
    "안녕하세요, 무엇을 도와드릴까요?",
    "물은 섭씨 백 도에서 끓어요.",
    "오늘 저녁은 김치찌개 어떠세요?",
    "한국의 수도는 서울이에요.",
    "네, 알겠습니다.",
)
CLIENTS = {"azure": AzureTts, "elevenlabs": ElevenLabsTts}


def _rank(values: list[float], p: float) -> float:
    """Nearest rank, as voice.stats."""
    values = sorted(values)
    return values[math.ceil(p * len(values)) - 1]


def _line(name: str, values: list[float]) -> str:
    if not values:
        return f"{name}: n=0"
    return f"{name}: n={len(values)} median={_rank(values, 0.5):.0f} ms p90={_rank(values, 0.9):.0f} ms"


async def first_chunks(db, provider: str, runs: int) -> list[float]:
    """Milliseconds from asking for a sentence to its first audio chunk, `runs` sentences on one open client."""
    entry = VoiceEntry.model_validate({"provider": provider})
    client = CLIENTS[provider](entry.for_device(tts=True))
    await client.start(await tokens.mint(entry, "tts", KeyStore(db)))
    times = []
    try:
        for seq in range(runs):
            start = time.perf_counter()
            first = None
            async for chunk in client.say(seq, SENTENCES[seq % len(SENTENCES)]):
                if chunk.pcm and first is None:
                    first = (time.perf_counter() - start) * 1000
            if first is not None:
                times.append(first)
    finally:
        await client.close()
    return times


def turn_gaps(turns: list[dict]) -> dict[str, list[float]]:
    """`first_sound - first_audio_sent` of every turn that has both, by the provider that played its first sound."""
    gaps: dict[str, list[float]] = {}
    for t in turns:
        marks = t["marks"]
        if t.get("tts") and marks.get("first_sound") is not None and marks.get("first_audio_sent") is not None:
            gaps.setdefault(t["tts"], []).append(marks["first_sound"] - marks["first_audio_sent"])
    return gaps


async def main(runs: int, since: str | None) -> None:
    db = await Db.connect(Config.load(), "owner")
    gaps = turn_gaps(await db.select("voice_turns", order="id", gt={"created_at": since} if since else None))
    link = gaps.get("local", [])
    print("Device side today (voice_turns, Say or first frame sent -> first sound):")
    for provider, values in sorted(gaps.items()):
        print("  " + _line(provider + (" (link and playback start)" if provider == "local" else ""), values))
    print(f"From this computer ({runs} sentences each, request -> first audio chunk):")
    for provider in CLIENTS:
        try:
            times = await first_chunks(db, provider, runs)
        except Exception as e:  # noqa: BLE001 - no key, refused, or down: the next provider is still measured
            print(f"  {provider}: not measured ({type(e).__name__})")
            continue
        print("  " + _line(provider, times))
        if times and link:
            estimate = _rank(times, 0.5) + _rank(link, 0.5)
            today = f", device side today {_rank(gaps[provider], 0.5):.0f} ms" if gaps.get(provider) else ""
            print(f"  {provider} from voice, estimated median first sound after Say: {estimate:.0f} ms{today}")


def demo() -> None:
    assert _rank([3, 1, 2], 0.5) == 2 and _rank([1, 2, 3, 4], 0.9) == 4
    turns = [
        {"tts": "local", "marks": {"first_audio_sent": 100, "first_sound": 180}},
        {"tts": "azure", "marks": {"first_audio_sent": 100, "first_sound": 400}},
        {"tts": "azure", "marks": {"first_audio_sent": 100}},
        {"tts": None, "marks": {}},
    ]
    assert turn_gaps(turns) == {"local": [80], "azure": [300]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Cloud TTS first sound: from voice over the link vs on the device.")
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--since", help="only voice turns created after this time (ISO), e.g. 2026-12-14")
    args = parser.parse_args()
    demo()
    asyncio.run(main(args.runs, args.since))
