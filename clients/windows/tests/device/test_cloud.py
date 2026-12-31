"""The cloud clients against local fake servers (ElevenLabs) and offline SDK objects (Azure): no provider is called."""

import asyncio
import base64
import json
import threading
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.asyncio.server import serve

from clark.device import cloud
from clark.protocol.contracts import EntryToken, ProviderEntry

WAIT = 5  # test-only bound on a handshake or an event


def _token(value: str, region: str | None = None) -> EntryToken:
    return EntryToken(token=value, expires_at=datetime.now(UTC) + timedelta(minutes=10), region=region)


@pytest.fixture
async def fake(monkeypatch):
    """A WebSocket server standing in for api.elevenlabs.io; `script(ws, path)` plays the provider."""
    state = {"script": None, "paths": [], "received": []}

    async def handler(ws):
        state["paths"].append(ws.request.path)
        await state["script"](ws, state)

    async with serve(handler, "127.0.0.1", 0) as server:
        monkeypatch.setattr(cloud, "ELEVENLABS_WS", f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        yield state


def query(path: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(path).query).items()}


async def test_elevenlabs_stt_session(fake):
    events = []
    done = asyncio.Event()

    async def script(ws, state):
        await ws.send(json.dumps({"message_type": "session_started", "session_id": "x"}))
        chunk = json.loads(await ws.recv())
        state["received"].append(chunk)
        await ws.send(json.dumps({"message_type": "partial_transcript", "text": "불"}))
        await ws.send(json.dumps({"message_type": "committed_transcript", "text": "불 켜"}))
        for informational in ("warning", "keyterms_update_rejected", "diarized_transcript", "something_new"):
            await ws.send(json.dumps({"message_type": informational}))  # not errors: ignored
        await ws.send(json.dumps({"message_type": "quota_exceeded", "error": "over"}))
        await ws.wait_closed()

    fake["script"] = script

    def failed(e):
        events.append(("failed", str(e), e.refused))
        done.set()

    stt = cloud.ElevenLabsStt(
        ProviderEntry(provider="elevenlabs"),
        lambda t: events.append(("partial", t)),
        lambda t: events.append(("final", t)),
        failed,
    )
    await stt.start(_token("tok-1"))
    stt.feed(b"\x01\x00" * 320)
    await asyncio.wait_for(done.wait(), WAIT)
    await stt.close()
    q = query(fake["paths"][0])
    assert urlsplit(fake["paths"][0]).path == "/v1/speech-to-text/realtime"
    assert q == {
        "model_id": "scribe_v3_live",
        "token": "tok-1",
        "audio_format": "pcm_16000",
        "language_code": "ko",
        "commit_strategy": "vad",
        "vad_silence_threshold_secs": "0.3",
    }
    chunk = fake["received"][0]
    assert chunk["message_type"] == "input_audio_chunk" and chunk["sample_rate"] == 16000
    assert base64.b64decode(chunk["audio_base_64"]) == b"\x01\x00" * 320
    # a quota is not a refused token: the next entry at once
    assert events == [("partial", "불"), ("final", "불 켜"), ("failed", "quota_exceeded", False)]


def test_elevenlabs_error_kinds():
    assert [
        e.refused
        for e in map(
            cloud._error,
            [
                {"message_type": "auth_error"},
                {"message_type": "session_time_limit_exceeded"},
                {"message_type": "rate_limited"},
                {"message_type": "error"},
            ],
        )
    ] == [True, False, False, False]


async def test_elevenlabs_stt_backlog_in_paced_chunks(fake):
    received = []
    got_all = asyncio.Event()
    audio = bytes(range(256)) * 375  # 3 s at 16 kHz s16le, fed at once (a replay)

    async def script(ws, state):
        await ws.send(json.dumps({"message_type": "session_started"}))
        while sum(len(r) for r in received) < len(audio):
            received.append(base64.b64decode(json.loads(await ws.recv())["audio_base_64"]))
        got_all.set()
        await ws.wait_closed()

    fake["script"] = script
    stt = cloud.ElevenLabsStt(ProviderEntry(provider="elevenlabs"), print, print, print)
    await stt.start(_token("tok"))
    for i in range(0, len(audio), 640):
        stt.feed(audio[i : i + 640])
    await asyncio.wait_for(got_all.wait(), WAIT)
    await stt.close()
    assert b"".join(received) == audio
    size = cloud.ELEVENLABS_CHUNK_BYTES  # ElevenLabs' client-side example: 8,192 bytes every 100 ms
    assert size == 8192 and [len(r) for r in received] == [size] * (len(audio) // size) + [len(audio) % size]


async def test_elevenlabs_stt_refused_at_start(fake):
    async def script(ws, state):
        await ws.send(json.dumps({"message_type": "auth_error", "error": "bad token"}))

    fake["script"] = script
    stt = cloud.ElevenLabsStt(ProviderEntry(provider="elevenlabs"), print, print, print)
    with pytest.raises(cloud.ProviderError) as e:
        await stt.start(_token("used"))
    assert e.value.refused and "bad token" not in str(e.value)


async def test_elevenlabs_tts_sentence_with_timings(fake):
    pcm = b"\x02\x00" * 1600  # 100 ms at 16 kHz

    async def script(ws, state):
        text = json.loads(await ws.recv())
        close = json.loads(await ws.recv())
        state["received"] += [text, close]
        context = text["context_id"]
        for chars, starts in (["네", ","], [0, 40]), ([" ", "좋"], [0, 50]):
            await ws.send(
                json.dumps(
                    {
                        "audio": base64.b64encode(pcm).decode(),
                        "contextId": context,
                        "alignment": {"chars": chars, "charStartTimesMs": starts, "charDurationsMs": [40, 50]},
                    }
                )
            )
        await ws.send(json.dumps({"isFinal": True, "contextId": context}))
        await ws.wait_closed()

    fake["script"] = script
    tts = cloud.ElevenLabsTts(ProviderEntry(provider="elevenlabs", voice="v 1"))
    await tts.start(_token("tok-2"))
    chunks = [c async for c in tts.say(7, "네, 좋")]
    await tts.close()
    path = fake["paths"][0]
    assert urlsplit(path).path == "/v1/text-to-speech/v%201/multi-stream-input"
    assert query(path) == {
        "single_use_token": "tok-2",
        "model_id": "eleven_flash_v2_5",
        "output_format": "pcm_16000",
        "inactivity_timeout": "180",
    }
    assert fake["received"] == [
        {"text": "네, 좋 ", "context_id": "s7", "flush": True},
        {"context_id": "s7", "close_context": True},
    ]
    assert [c.pcm for c in chunks] == [pcm, pcm]
    # chunk-relative times moved to the sentence: the second chunk starts at 100 ms
    assert [c.timings for c in chunks] == [[(40, 1), (90, 2)], [(140, 3), (200, 4)]]


def test_azure_config():
    import azure.cognitiveservices.speech as speechsdk

    entry = ProviderEntry(provider="azure", voice="ko-KR-Haena:MAI-Voice-2.1-Flash")
    config = cloud.azure_config(entry, _token("tok-3", "swedencentral"))
    assert config.get_property(speechsdk.PropertyId.Speech_SegmentationSilenceTimeoutMs) == "300"
    assert config.speech_recognition_language == "ko-KR"
    assert config.speech_synthesis_voice_name == entry.voice
    assert config.authorization_token == "tok-3"
    assert config.region == "swedencentral"  # the token's: the entry has none


async def test_azure_tts_cancel_ignores_the_stopped_synthesis():
    """A cut stops the synthesis: its own cancellation is no failure, its late audio reaches no sentence, and the next
    sentence starts only once the stop has finished."""
    import azure.cognitiveservices.speech as speechsdk

    order: list[str] = []
    started = {"one": threading.Event(), "two": threading.Event()}  # set once that sentence's start returned

    class Future:
        def __init__(self, name, then=None):
            self.name, self.then = name, then

        def get(self):
            order.append(self.name)
            if self.then is not None:
                self.then.set()

    class Synth:
        def start_speaking_text_async(self, text):
            return Future(f"start {text}", started[text])

        def stop_speaking_async(self):
            return Future("stopped")

    class Canceled:  # the SDK's event for the synthesis we stopped
        class result:
            class cancellation_details:
                reason = speechsdk.CancellationReason.CancelledByUser
                error_code = speechsdk.CancellationErrorCode.NoError

    tts = cloud.AzureTts(ProviderEntry(provider="azure"))
    tts._synth, tts._loop = Synth(), asyncio.get_running_loop()

    async def collect(seq, text, events):
        task = asyncio.create_task(_chunks(tts.say(seq, text)))
        await asyncio.to_thread(started[text].wait, WAIT)  # its queue is in place: the events reach it in order
        for event in events:
            event()
        return task

    # our own stop reported while the sentence is still being said: no failure; then the cut ends it
    first = await collect(0, "one", [lambda: tts._canceled(Canceled), tts.cancel])
    assert await first == []
    tts._canceled(Canceled)  # late: after the stop
    tts._put(cloud.Chunk(b"\x09\x00"))
    second = await collect(
        1, "two", [lambda: tts._put(cloud.Chunk(b"\x02\x00")), lambda: tts._canceled(Canceled), lambda: tts._put(None)]
    )
    assert await second == [b"\x02\x00"]
    assert order == ["start one", "stopped", "start two"]


async def _chunks(sentence) -> list[bytes]:
    return [chunk.pcm async for chunk in sentence]


async def test_azure_tts_cut_while_starting_stops_after_the_start():
    """A cut between a sentence's turn and the synthesis starting: the stop sent then may come before the synthesis
    begins, so it is stopped again once the start returns, and the next sentence waits for that stop."""
    order: list[str] = []
    started = threading.Event()
    go = threading.Event()

    class Future:
        def __init__(self, name, gate=None):
            self.name, self.gate = name, gate

        def get(self):
            if self.gate is not None:
                started.set()
                self.gate.wait(WAIT)
            order.append(self.name)

    class Synth:
        def start_speaking_text_async(self, text):
            return Future(f"start {text}", go)

        def stop_speaking_async(self):
            order.append("stop")
            return Future("stopped")

    tts = cloud.AzureTts(ProviderEntry(provider="azure"))
    tts._synth, tts._loop = Synth(), asyncio.get_running_loop()
    sentence = asyncio.create_task(_chunks(tts.say(0, "one")))
    await asyncio.to_thread(started.wait, WAIT)
    tts.cancel()  # the cut, while the start is still running
    go.set()
    assert await asyncio.wait_for(sentence, WAIT) == []
    assert order == ["stop", "start one", "stop"]


async def test_azure_tts_cut_while_waiting_for_its_turn_never_starts():
    """A sentence waiting behind the one being said when the cut comes is cut too: it never starts synthesizing."""
    order: list[str] = []
    started = threading.Event()
    go = threading.Event()

    class Future:
        def __init__(self, name, gate=None):
            self.name, self.gate = name, gate

        def get(self):
            if self.gate is not None:
                started.set()
                self.gate.wait(WAIT)
            order.append(self.name)

    class Synth:
        def start_speaking_text_async(self, text):
            return Future(f"start {text}", go if text == "one" else None)

        def stop_speaking_async(self):
            return Future("stopped")

    tts = cloud.AzureTts(ProviderEntry(provider="azure"))
    tts._synth, tts._loop = Synth(), asyncio.get_running_loop()
    first = asyncio.create_task(_chunks(tts.say(0, "one")))
    await asyncio.to_thread(started.wait, WAIT)
    second = asyncio.create_task(_chunks(tts.say(1, "two")))
    await asyncio.sleep(0.01)  # it waits for the first's turn
    tts.cancel()
    go.set()
    assert await asyncio.wait_for(first, WAIT) == [] and await asyncio.wait_for(second, WAIT) == []
    assert "start two" not in order


def test_azure_word_timing():
    # a word at 1.2 s for 300 ms, characters 4-6 of the sentence
    assert cloud.word_timing(12_000_000, 300.0, 4, 2) == (1500, 6)


async def test_elevenlabs_tts_closed_between_sentences_is_idle(fake):
    async def script(ws):
        await ws.close(1008, "input_timeout_exceeded")

    fake["script"] = script
    tts = cloud.ElevenLabsTts(ProviderEntry(provider="elevenlabs", voice="v"))
    await tts.start(_token("tok"))
    await asyncio.wait(tts._tasks, timeout=5)
    with pytest.raises(cloud.ProviderError) as e:
        [c async for c in tts.say(0, "네")]
    assert e.value.idle and not e.value.refused
    await tts.close()
