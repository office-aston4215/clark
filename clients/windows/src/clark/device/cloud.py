"""Cloud STT and TTS on the device, each on a short-lived token from `voice`.

Every client speaks 16 kHz s16le mono both ways. STT: `start(token)`, `feed(pcm)`, `close()`; events through the
callbacks `on_partial(text)`, `on_final(text)`, `on_failed(ProviderError)` on the event loop. TTS: `start(token)`,
`say(seq, text)` yields `Chunk`s (PCM with the characters heard by a time), `cancel()` drops what is being said,
`close()`. `renew(token)` hands a fresh token to a client that keeps one (Azure); a single-use token is spent at
`start`. Neither client has a timeout or retry of its own (D-Z): a failure goes to the device's next entry.

Checked against the providers' docs (2026-12-10; no keyed call was made, the owner's cloud check makes one):
- ElevenLabs realtime STT: wss://api.elevenlabs.io/v1/speech-to-text/realtime with `model_id`, `token` (a single-use
  token), `audio_format`, `language_code`, `commit_strategy` (`vad`) and `vad_silence_threshold_secs` (0.192-3.0 s);
  `session_started` first, then `partial_transcript` / `committed_transcript`; errors arrive as their own message
  types (`auth_error`, `quota_exceeded`, ...); audio goes up as `input_audio_chunk` with `audio_base_64`
  (https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime,
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/transcripts-and-commit-strategies,
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/event-reference).
- ElevenLabs TTS: wss://api.elevenlabs.io/v1/text-to-speech/{voice}/multi-stream-input with `single_use_token`,
  `model_id`, `output_format`, `inactivity_timeout` (at most 180 s); one context per sentence (`context_id`, `flush`,
  `close_context`), answered with `audio` + `alignment` (`chars`, `charStartTimesMs`, `charDurationsMs`, relative to
  the chunk) and an `isFinal` per context
  (https://elevenlabs.io/docs/api-reference/text-to-speech/v-1-text-to-speech-voice-id-multi-stream-input).
- Azure Speech (SDK azure-cognitiveservices-speech, read in the installed package): `SpeechConfig(auth_token=,
  region=)`, `PropertyId.Speech_SegmentationSilenceTimeoutMs` (100-5000 ms,
  https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-recognize-speech), a `PushAudioInputStream`
  (16 kHz 16-bit mono by default), `recognizing` / `recognized` / `canceled`; the recognizer's and synthesizer's
  `authorization_token` setter is how a token is refreshed before it expires (the SDK's own note); TTS
  `Raw16Khz16BitMonoPcm`, `synthesizing` chunks and `synthesis_word_boundary` (audio offset in 100 ns ticks, text
  offset and word length in characters).
"""

import asyncio
import base64
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from clark.device.vad import RATE
from clark.protocol.contracts import EntryToken, ProviderEntry
from clark.protocol.device import (
    AZURE_SEGMENTATION_SILENCE_MS,
    ELEVENLABS_BACKLOG_PACE_SECONDS,
    ELEVENLABS_CHUNK_BYTES,
    ELEVENLABS_IDLE_SECONDS,
    ELEVENLABS_VAD_SILENCE_SECONDS,
)

log = logging.getLogger("clark.device")

ELEVENLABS_WS = "wss://api.elevenlabs.io"
ELEVENLABS_STT_MODEL = "scribe_v3_live"  # an entry without `model`
ELEVENLABS_TTS_MODEL = "eleven_flash_v2_5"
# ElevenLabs realtime STT's documented error message types (event reference); any other message type is informational
# (`warning`, `keyterms_update_rejected`, ...) and ignored. Refused: the token or the account was refused (a new token
# is asked for). Every one of them goes to the next entry at once.
ELEVENLABS_ERRORS = {
    "error",
    "auth_error",
    "quota_exceeded",
    "commit_throttled",
    "unaccepted_terms",
    "rate_limited",
    "queue_overflow",
    "resource_exhausted",
    "session_time_limit_exceeded",
    "input_error",
    "invalid_request",
    "chunk_size_exceeded",
    "insufficient_audio_activity",
    "transcriber_error",
}
ELEVENLABS_REFUSED = {"auth_error", "unaccepted_terms"}
LANGUAGE = "ko"
AZURE_LANGUAGE = "ko-KR"


class ProviderError(Exception):
    """A provider failed; the device goes to the next entry, never the same one again. `refused`:
    its token or account was refused (ask for a new token). `idle`: it closed between two sentences (ElevenLabs does
    after ELEVENLABS_IDLE_SECONDS), so nothing was asked of it that failed: the same entry is opened again, once a
    sentence. The Android twin carries the same marks."""

    def __init__(self, why: str, refused: bool = False, idle: bool = False):
        super().__init__(why)
        self.refused, self.idle = refused, idle


@dataclass
class Chunk:
    """TTS audio of one sentence; `timings`: (ms from the sentence's start, characters heard once that ms played)."""

    pcm: bytes
    timings: list[tuple[int, int]] = field(default_factory=list)


# --- ElevenLabs


async def _connect(url: str):
    """The socket, or ProviderError: a 401/403 at the handshake is a refused token."""
    try:
        return await connect(url, max_size=None)
    except InvalidStatus as e:
        raise ProviderError(f"handshake {e.response.status_code}", e.response.status_code in (401, 403)) from None
    except (OSError, WebSocketException) as e:
        raise ProviderError(type(e).__name__) from None


class ElevenLabsStt:
    def __init__(
        self,
        entry: ProviderEntry,
        on_partial: Callable[[str], None],
        on_final: Callable[[str], None],
        on_failed: Callable[[ProviderError], None],
    ):
        self.entry, self.on_partial, self.on_final, self.on_failed = entry, on_partial, on_final, on_failed
        self.name = "elevenlabs"
        self.single_use = True  # its token is spent when its socket opens: the device asks for a new one at once
        self._ws = None
        self._audio = bytearray()  # fed, not sent yet
        self._fed = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    def url(self, token: str) -> str:
        query = {
            "model_id": self.entry.model or ELEVENLABS_STT_MODEL,
            "token": token,
            "audio_format": f"pcm_{RATE}",
            "language_code": LANGUAGE,
            "commit_strategy": "vad",
            "vad_silence_threshold_secs": ELEVENLABS_VAD_SILENCE_SECONDS,
        }
        return f"{ELEVENLABS_WS}/v1/speech-to-text/realtime?{urlencode(query)}"

    async def start(self, token: EntryToken) -> None:
        ws = self._ws = await _connect(self.url(token.token))
        first = json.loads(await ws.recv())
        if first.get("message_type") != "session_started":
            await ws.close()
            raise _error(first)
        self._tasks = [asyncio.create_task(self._send(ws)), asyncio.create_task(self._receive(ws))]

    def feed(self, pcm: bytes) -> None:
        self._audio += pcm
        self._fed.set()

    def renew(self, token: EntryToken) -> None:
        pass  # a single-use token: spent at start

    async def _send(self, ws) -> None:
        with contextlib.suppress(ConnectionClosed):  # the receiver reports it
            while True:
                await self._fed.wait()
                self._fed.clear()
                while self._audio:
                    pcm = bytes(self._audio[:ELEVENLABS_CHUNK_BYTES])
                    del self._audio[:ELEVENLABS_CHUNK_BYTES]
                    await ws.send(
                        json.dumps(
                            {
                                "message_type": "input_audio_chunk",
                                "commit": False,
                                "sample_rate": RATE,
                                "audio_base_64": base64.b64encode(pcm).decode(),
                            }
                        )
                    )
                    if len(self._audio) >= ELEVENLABS_CHUNK_BYTES:  # a backlog: paced
                        await asyncio.sleep(ELEVENLABS_BACKLOG_PACE_SECONDS)

    async def _receive(self, ws) -> None:
        try:
            async for raw in ws:
                message = json.loads(raw)
                kind = message.get("message_type")
                if kind == "partial_transcript":
                    self.on_partial(message.get("text", ""))
                elif kind == "committed_transcript":
                    self.on_final(message.get("text", ""))
                elif kind in ELEVENLABS_ERRORS:
                    self.on_failed(_error(message))
                    return
            self.on_failed(ProviderError("closed"))
        except ConnectionClosed as e:
            self.on_failed(ProviderError(f"closed {e.rcvd.code if e.rcvd else ''}"))

    async def close(self) -> None:
        await _stop(self._tasks, self._ws)


def _error(message: dict) -> ProviderError:
    kind = str(message.get("message_type") or message.get("type") or "unknown")
    # never the message's text: it may quote the request
    return ProviderError(kind, kind in ELEVENLABS_REFUSED)


async def _stop(tasks: list[asyncio.Task], ws) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if ws is not None:
        await ws.close()


class ElevenLabsTts:
    def __init__(self, entry: ProviderEntry):
        self.entry = entry
        self.name = "elevenlabs"
        self.single_use = True  # its token is spent when its socket opens: the device asks for a new one at once
        self._ws = None
        self._contexts: dict[str, asyncio.Queue] = {}
        self._tasks: list[asyncio.Task] = []  # the receiver and any close_context sends

    def url(self, token: str) -> str:
        query = {
            "single_use_token": token,
            "model_id": self.entry.model or ELEVENLABS_TTS_MODEL,
            "output_format": f"pcm_{RATE}",
            "inactivity_timeout": ELEVENLABS_IDLE_SECONDS,
        }
        return f"{ELEVENLABS_WS}/v1/text-to-speech/{quote(self.entry.voice or '', safe='')}/multi-stream-input?{urlencode(query)}"

    async def start(self, token: EntryToken) -> None:
        ws = self._ws = await _connect(self.url(token.token))
        self._tasks = [asyncio.create_task(self._receive(ws))]

    def renew(self, token: EntryToken) -> None:
        pass

    async def _receive(self, ws) -> None:
        why = ProviderError("closed")
        try:
            async for raw in ws:
                message = json.loads(raw)
                queue = self._contexts.get(message.get("contextId") or "")
                if "error" in message:  # the TTS socket documents no error format: its text is never kept
                    why = ProviderError("error")
                    break
                if queue is not None:
                    queue.put_nowait(message)
        except ConnectionClosed as e:
            refused = e.rcvd is not None and e.rcvd.code == 1008
            why = ProviderError(f"closed {e.rcvd.code if e.rcvd else ''}", refused)
        for queue in self._contexts.values():
            queue.put_nowait(why)
        self._ws = None
        await ws.close()  # after an error frame the socket may still be open

    async def say(self, seq: int, text: str) -> AsyncIterator[Chunk]:
        if self._ws is None:
            raise ProviderError("closed", idle=True)
        context = f"s{seq}"
        queue = self._contexts[context] = asyncio.Queue()
        try:
            await self._ws.send(json.dumps({"text": text + " ", "context_id": context, "flush": True}))
            await self._ws.send(json.dumps({"context_id": context, "close_context": True}))
            at_ms, chars = 0, 0  # audio before this chunk; characters aligned so far
            while True:
                message = await queue.get()
                if isinstance(message, ProviderError):
                    raise message
                if message.get("audio"):
                    pcm = base64.b64decode(message["audio"])
                    timings, chars = _alignment(message.get("alignment"), at_ms, chars, len(text))
                    at_ms += len(pcm) * 1000 // (2 * RATE)
                    yield Chunk(pcm, timings)
                if message.get("isFinal"):
                    return
        except ConnectionClosed:
            raise ProviderError("closed") from None
        finally:
            del self._contexts[context]

    def cancel(self) -> None:
        """Closes every context in progress; their `say` iterators end."""
        for context, queue in self._contexts.items():
            queue.put_nowait({"isFinal": True})
            if self._ws is not None:
                task = asyncio.create_task(_quiet_send(self._ws, {"context_id": context, "close_context": True}))
                self._tasks.append(task)  # referenced until close

    async def close(self) -> None:
        if self._ws is not None:
            await _quiet_send(self._ws, {"close_socket": True})
        await _stop(self._tasks, self._ws)


async def _quiet_send(ws, message: dict) -> None:
    with contextlib.suppress(ConnectionClosed):
        await ws.send(json.dumps(message))


def _alignment(alignment: dict | None, at_ms: int, chars: int, limit: int) -> tuple[list[tuple[int, int]], int]:
    """ElevenLabs' per-chunk character times as (ms from the sentence start, characters heard by then): a character
    counts once it finished playing. Capped at the sentence's length (the trailing space sent with it)."""
    if not alignment:
        return [], chars
    timings = []
    for start, duration in zip(
        alignment.get("charStartTimesMs", []), alignment.get("charDurationsMs", []), strict=False
    ):
        chars = min(chars + 1, limit)
        timings.append((at_ms + start + duration, chars))
    return timings, chars


# --- Azure


def azure_config(entry: ProviderEntry, token: EntryToken):
    import azure.cognitiveservices.speech as speechsdk  # here: a device without an Azure entry never loads it

    config = speechsdk.SpeechConfig(auth_token=token.token, region=token.region)
    config.speech_recognition_language = AZURE_LANGUAGE
    config.set_property(speechsdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(AZURE_SEGMENTATION_SILENCE_MS))
    if entry.voice:
        config.speech_synthesis_voice_name = entry.voice
    config.set_speech_synthesis_output_format(speechsdk.SpeechSynthesisOutputFormat.Raw16Khz16BitMonoPcm)
    return config


def _azure_error(code) -> ProviderError:
    """Refused: authentication, or Forbidden (a free key out of quota). Every code goes to the next entry at once."""
    import azure.cognitiveservices.speech as speechsdk

    codes = speechsdk.CancellationErrorCode
    return ProviderError(f"canceled {code.name}", code in (codes.AuthenticationFailure, codes.Forbidden))


class AzureStt:
    def __init__(
        self,
        entry: ProviderEntry,
        on_partial: Callable[[str], None],
        on_final: Callable[[str], None],
        on_failed: Callable[[ProviderError], None],
    ):
        self.entry, self.on_partial, self.on_final, self.on_failed = entry, on_partial, on_final, on_failed
        self.name = "azure"
        self.single_use = False  # its token is renewed in place (`renew`)
        self._push: Any = None  # the Speech SDK's objects (no type information), made in `start`
        self._recognizer: Any = None
        self.region: str | None = None  # of the running recognizer: a token for another region ends it (`voice`)

    async def start(self, token: EntryToken) -> None:
        import azure.cognitiveservices.speech as speechsdk

        self.region = token.region
        loop = asyncio.get_running_loop()
        self._push = speechsdk.audio.PushAudioInputStream()
        self._recognizer = speechsdk.SpeechRecognizer(
            azure_config(self.entry, token), speechsdk.audio.AudioConfig(stream=self._push)
        )
        # The SDK calls these on its own threads.
        self._recognizer.recognizing.connect(lambda e: loop.call_soon_threadsafe(self.on_partial, e.result.text))
        self._recognizer.recognized.connect(
            lambda e: (
                e.result.reason == speechsdk.ResultReason.RecognizedSpeech
                and loop.call_soon_threadsafe(self.on_final, e.result.text)
            )
        )

        def canceled(e):
            details = e.cancellation_details
            if details.reason == speechsdk.CancellationReason.Error:
                loop.call_soon_threadsafe(self.on_failed, _azure_error(details.code))

        self._recognizer.canceled.connect(canceled)
        await asyncio.to_thread(lambda: self._recognizer.start_continuous_recognition_async().get())

    def feed(self, pcm: bytes) -> None:
        self._push.write(pcm)

    def renew(self, token: EntryToken) -> None:
        self._recognizer.authorization_token = token.token

    async def close(self) -> None:
        if self._recognizer is not None:
            self._push.close()
            await asyncio.to_thread(lambda: self._recognizer.stop_continuous_recognition_async().get())


def word_timing(audio_offset: int, duration_ms: float, text_offset: int, word_length: int) -> tuple[int, int]:
    """An Azure word boundary as (ms from the sentence start when the word has played, characters heard by then)."""
    return round(audio_offset / 10_000 + duration_ms), text_offset + word_length


class AzureTts:
    def __init__(self, entry: ProviderEntry):
        self.entry = entry
        self.name = "azure"
        self.single_use = False  # its token is renewed in place (`renew`)
        self._synth: Any = None  # the Speech SDK's objects (no type information), made in `start`
        # The sentence being said; None after a cut, so the stopped synthesis's late events reach no sentence.
        self._queue: asyncio.Queue | None = None
        self._stopping: Any = None  # the stop of a cut synthesis: the next sentence starts once it finished
        self._lock = asyncio.Lock()  # one sentence at a time: the SDK's events carry no sentence of ours
        self._cuts = 0  # cuts so far: a sentence asked for before one never starts (as Kotlin's AzureTurns)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._connection: Any = None  # held for the synthesizer's life
        self._closed = False
        self.region: str | None = None  # of the running synthesizer: a token for another region ends it (`voice`)

    async def start(self, token: EntryToken) -> None:
        import azure.cognitiveservices.speech as speechsdk

        self.region = token.region
        self._loop = asyncio.get_running_loop()
        self._synth = speechsdk.SpeechSynthesizer(azure_config(self.entry, token), audio_config=None)
        self._synth.synthesizing.connect(lambda e: self._put(Chunk(bytes(e.result.audio_data))))
        self._synth.synthesis_word_boundary.connect(
            lambda e: (
                e.text_offset >= 0
                and self._put(
                    word_timing(e.audio_offset, e.duration.total_seconds() * 1000, e.text_offset, e.word_length)
                )
            )
        )
        self._synth.synthesis_completed.connect(lambda e: self._put(None))
        self._synth.synthesis_canceled.connect(self._canceled)
        # Connects now, not at the first sentence (Microsoft's latency guide); `open` returns before it is up, and its
        # argument matters only to recognizers (the installed SDK 1.53.1's docstring).
        self._connection = speechsdk.Connection.from_speech_synthesizer(self._synth)
        self._connection.open(True)

    def _put(self, item) -> None:
        """From the SDK's threads: to the sentence being said, if any."""
        queue, loop = self._queue, self._loop
        if queue is not None and loop is not None:
            loop.call_soon_threadsafe(queue.put_nowait, item)

    def _canceled(self, e) -> None:
        import azure.cognitiveservices.speech as speechsdk

        details = e.result.cancellation_details
        if details.reason != speechsdk.CancellationReason.CancelledByUser:  # our own stop is no failure
            self._put(_azure_error(details.error_code))

    def renew(self, token: EntryToken) -> None:
        self._synth.authorization_token = token.token

    async def say(self, seq: int, text: str) -> AsyncIterator[Chunk]:
        cuts = self._cuts
        async with self._lock:
            if self._cuts != cuts:  # cut while it waited for its turn: never started
                return
            if self._stopping is not None:
                stopping, self._stopping = self._stopping, None
                await asyncio.to_thread(stopping.get)
            if self._closed:  # closed (it failed) while this sentence waited: the next entry says it
                raise ProviderError("closed")
            self._queue = queue = asyncio.Queue()
            await asyncio.to_thread(lambda: self._synth.start_speaking_text_async(text).get())
            if self._queue is not queue:  # cut while starting: that stop may have come first, so stop it now
                self._stopping = self._synth.stop_speaking_async()
            timings: list[tuple[int, int]] = []
            try:
                while (item := await queue.get()) is not None:
                    if isinstance(item, ProviderError):
                        raise item
                    if isinstance(item, tuple):
                        timings.append(item)
                    elif item.pcm:
                        yield Chunk(item.pcm, timings)
                        timings = []
                if timings:
                    yield Chunk(b"", timings)
            finally:
                self._queue = None

    def cancel(self) -> None:
        self._cuts += 1
        if self._queue is not None:
            self._queue.put_nowait(None)
            self._queue = None
            self._stopping = self._synth.stop_speaking_async()

    async def close(self) -> None:
        """Every sentence still on it ends with an error, never as said: the one being said (its stopped synthesis
        sends only our own CancelledByUser) and those waiting for their turn, so the next entry says them."""
        self._closed = True
        if self._queue is not None:
            self._queue.put_nowait(ProviderError("closed"))
            self._queue = None
        if self._synth is not None:
            await asyncio.to_thread(lambda: self._synth.stop_speaking_async().get())
