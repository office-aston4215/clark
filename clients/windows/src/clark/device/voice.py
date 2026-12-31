"""A voice conversation on this device: the microphone, Silero VAD, the cloud STT and TTS
clients on tokens from `voice`, local STT and TTS through the link, playback, cut-in and fallback.

Messages from `voice` come in through `handle`, audio frames through `frame`; everything for `voice` goes out through
`send` (a contract message or a binary `BinaryFrame`). The rules, which the Android app keeps too:
- Tokens: `provider_tokens`. A single-use token (`client.single_use`: ElevenLabs) is spent when its socket opens and a
  new one is asked for at once (`TokensWanted`); a refused one is dropped and asked for again.
- `TalkStart` opens the microphone and the first STT and TTS entries in order. While walking the entries at
  `TalkStart`, a cloud entry with no token, or one within TOKEN_MARGIN_SECONDS of expiry, is asked for
  (`TokensWanted`) and started on the answer; a None answer moves to the next entry (D-CX). Later (a fallback), an
  entry with no usable token is skipped at once. An entry that fails to connect is closed and skipped for the next.
  `local` STT sends the microphone upstream as `BinaryFrame.MIC`; `local` TTS plays the `BinaryFrame.TTS` frames that
  follow a `SayLocal`.
- A provider that fails mid-conversation goes to the next entry, never the same one again; a TTS
  socket that closed because nothing was said for long is no failure, and its entry is opened again. Each new
  problem of an entry (its first in a run of the same failure, until the entry works again) is logged and sent to
  `voice` as `ProviderFailed`, which tells Core. The audio of the current utterance since its onset (and PRE_SPEECH_MS
  before it; at most UTTERANCE_KEEP_MS) is kept until the provider's final text and replayed to the provider that
  takes over, so nothing said is lost. With no STT entry left the device ends the conversation (`TalkEnded` "error").
- Speech: every VAD onset sends `SpeechStarted` and its end (LOCAL_PAUSE_MS of silence) `SpeechEnded`, so `voice`
  stops its silence clock while the owner speaks.
- Cut-in: on earphones a VAD onset pauses playback at once; a recognized word (a partial with a letter or digit, or
  `Stop` from `voice` for local STT) while Clark speaks sends `CutIn` and drops what was to be said; an onset that
  brought no word by LOCAL_PAUSE_MS of silence resumes from the start of the paused sentence (no message).
- Heard: `playback`. A sentence with no TTS entry left, or `local` in use (whose sound `voice` makes), is dropped
  unsaid. `TtsUsing` tells `voice` the TTS entry in use.
- Pre-listen: `pre_listen`. The kept frames go through `_frame`, then the live ones.
- Mute (the overlay's Mute button): while muted every microphone frame is replaced by silence, so nothing the owner
  says reaches STT or VAD, the turn in progress ends as a pause would, and the STT sockets stay fed. Windows speech
  (`system`) opens the microphone itself: its recognizer is stopped while muted and started again on unmute.
- `on_change()` is called when what the overlay shows of the conversation may have changed: it opened or ended, was
  muted or unmuted, its `state` changed, or another sentence started to play (`said`).
"""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Literal
from uuid import UUID

import numpy as np
from pydantic import BaseModel

from clark.device import cloud
from clark.device.cloud import ProviderError
from clark.device.entry_problems import EntryProblems
from clark.device.owner_turn import OwnerTurn
from clark.device.playback import Playback
from clark.device.pre_listen import PreListen
from clark.device.provider_tokens import Kind, ProviderTokens
from clark.device.system_voice import SystemStt, SystemTts
from clark.device.vad import (
    MODELS_DIR,
    VAD,
    VAD_THRESHOLD,
    Vad,
    has_word,
)
from clark.protocol.contracts import (
    BinaryFrame,
    CutIn,
    ProviderEntry,
    Say,
    SayLocal,
    SpeechEnded,
    SpeechStarted,
    Stop,
    TalkEnd,
    TalkEnded,
    TalkStart,
    Tokens,
    TtsUsing,
    Utterance,
)
from clark.protocol.device import (
    TOKEN_MARGIN_SECONDS,
)

log = logging.getLogger("clark.device")

# provider name -> its client (the interface: `cloud.py`)
STT = {"elevenlabs": cloud.ElevenLabsStt, "azure": cloud.AzureStt, "system": SystemStt}
TTS = {"elevenlabs": cloud.ElevenLabsTts, "azure": cloud.AzureTts, "system": SystemTts}

LEVEL_SECONDS = 0.05  # the overlay's waveform: about 20 levels a second


def level(pcm: bytes | bytearray) -> float:
    """RMS of s16le audio, 0 to 1."""
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    return float(np.sqrt(np.mean(samples**2))) if len(samples) else 0.0


class FrameVad:
    """Silero VAD on 20 ms frames: buffered into its 32 ms windows; `speech(pcm)` is the newest window's verdict."""

    def __init__(self):
        self._vad: Vad | None = None  # loaded at the first conversation

    def speech(self, pcm: bytes) -> bool:
        vad = self._vad
        assert vad is not None, "loaded at the first conversation"
        for window in vad.windows(pcm):
            self._last = vad.prob(window) >= VAD_THRESHOLD
        return self._last

    def reset(self) -> None:
        if self._vad is None:
            self._vad = Vad(MODELS_DIR / VAD)
        self._vad.reset()
        self._last = False


class DeviceVoice:
    """`send(message)` puts a message or frame on the link (false: not queued, the link is down). `earphones()` is the
    device's state. `mic`: `start(on_frame, on_lost)` / `stop()`, its callbacks on the event loop. `player`:
    `add(seq, rate, pcm)`, `clear()`, and it calls `on_position(seq, samples, drained)` on the event loop. `vad`:
    `speech(pcm)`, `reset()`. `stt`/`tts`: the cloud client classes by provider. `clock`: monotonic seconds (speech
    timing); `wall`: Unix seconds (token expiry)."""

    def __init__(
        self,
        send: Callable[[BaseModel | bytes], bool],
        earphones: Callable[[], bool],
        *,
        mic,
        player,
        vad,
        stt=STT,
        tts=TTS,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        ducker=None,
    ):
        self.ducker = ducker  # `down()` / `up()`: other apps' audio during a conversation; None: no ducking
        self.send, self.earphones, self.mic, self.player, self.vad = send, earphones, mic, player, vad
        self.stt_classes, self.tts_classes, self.clock, self.wall = stt, tts, clock, wall
        player.on_position = self._position
        self.tokens = ProviderTokens(send, wall)
        self.refresh = self.tokens.refresh  # runs for the app's life
        self.problems = EntryProblems(send)
        self.talk: TalkStart | None = None
        self.opened = 0  # when the last conversation opened here (ms)
        self.early = PreListen(mic)
        self.playback = Playback(player, send, clock, self._level)
        self.drop_pre_listen = self.early.drop  # the key's tap, or a key held with the link down
        self.on_call: Callable[[UUID | None], None] = lambda call_id: None  # a call's talk opened (id) or ended (None)
        self.on_change: Callable[[], None] = lambda: None  # see the module doc
        self.on_level: Callable[[float], None] = lambda value: None  # the sound that plays now, else the microphone's
        self._level_at = 0.0
        self._seen: tuple = (None, False, "connecting", None)
        self.tasks: set[asyncio.Task] = set()
        self.closing: set[asyncio.Task] = set()  # provider closes: never cancelled, referenced until done
        self._reset()

    def _reset(self) -> None:
        self.stt = self.tts = None
        self.stt_at = self.tts_at = -1
        self.local_stt = False
        self.tts_ready = asyncio.Event()
        self.switching = asyncio.Lock()  # one fallback at a time: concurrent sentences fail together
        self.hearing = asyncio.Lock()  # one mute or unmute of Windows speech at a time
        self.playback.reset()
        self.turn = OwnerTurn(self.vad, self.clock)
        self.mic_seq = 0
        self.muted = False

    @property
    def state(self) -> str:
        """What the open conversation does now, for the overlay."""
        if self.playback.speaking:
            return "speaking"
        if self.playback.paused:
            return "paused"
        if self.stt is None and not self.local_stt:
            return "connecting"  # nothing hears the owner yet, or a fallback starts
        return "muted" if self.muted else "listening"

    @property
    def said(self) -> str | None:
        """The sentence that played last in this conversation."""
        return self.playback.said

    def _changed(self) -> None:
        seen = (self.talk, self.muted, self.state, self.playback.said)
        if seen != self._seen:
            self._seen = seen
            try:
                self.on_change()
            except Exception:
                log.exception("the conversation's change was not shown")

    def _level(self, pcm: bytes | bytearray) -> None:
        now = self.clock()
        if now - self._level_at >= LEVEL_SECONDS:
            self._level_at = now
            self.on_level(level(pcm))

    def mute(self, on: bool) -> None:
        """The owner muted (or unmuted) the open conversation; a no-op without one."""
        if self.talk is not None:
            self.muted = on
            self._changed()
            if self.stt is not None and self.stt.name == "system":
                self._spawn(self._hear(self.stt))

    async def _hear(self, stt) -> None:
        """Windows speech opens the microphone itself, so silent frames do not mute it: it listens only while not
        muted. The state is read under the lock, so the last press wins."""
        async with self.hearing:
            if self.stt is not stt:
                return
            if self.muted:
                await stt.close()
                return
            try:
                await stt.start(None)
            except Exception as e:  # noqa: BLE001 - it does not start again: the next entry takes over
                self._spawn(
                    self._failed("stt", stt, e if isinstance(e, ProviderError) else ProviderError(type(e).__name__))
                )

    def end(self) -> None:
        """The owner ended the open conversation (the overlay's End): `voice` is told, then it closes here."""
        if self.talk is not None:
            self.send(TalkEnded(conversation_id=self.talk.conversation_id, reason="owner"))
            self._end()

    # --- from `voice`

    def handle(self, message: BaseModel) -> None:
        self._handle(message)
        self._changed()

    def _handle(self, message: BaseModel) -> None:
        if isinstance(message, Tokens):
            self._tokens(message)
        elif isinstance(message, TalkStart):
            self._open(message)
        elif self.talk is None:
            return
        elif isinstance(message, TalkEnd):
            if message.conversation_id == self.talk.conversation_id:
                self._end()
        elif isinstance(message, Say):
            self.playback.add(message)
            self._spawn(self._speak(message.seq, message.text))
        elif isinstance(message, SayLocal):
            self.playback.add(message)
        elif isinstance(message, Stop):
            self._stop_playback()

    def frame(self, data: bytes) -> None:
        kind, seq, pcm = BinaryFrame.unpack(data)  # a malformed frame raises: the link logs it and goes on
        if kind == BinaryFrame.TTS:
            self.playback.local_frame(seq, pcm)

    def link_lost(self) -> None:
        """The link dropped: `voice` closes the conversation itself; tokens asked for are asked again on the next."""
        self.tokens.link_lost()
        if self.talk is not None:
            self._end()
        else:
            self.early.drop("the link dropped")

    def pre_listen(self) -> None:
        """On the event loop. Opens the microphone ahead of the `TalkStart` (a no-op while a conversation is open);
        the key's `TalkWanted` is the caller's."""
        if self.talk is None:
            self.early.start()

    # --- tokens

    def _tokens(self, message: Tokens) -> None:
        self.tokens.take(message)
        for kind in ("stt", "tts"):
            provider, at = (self.stt, self.stt_at) if kind == "stt" else (self.tts, self.tts_at)
            if provider is not None and (t := self.tokens.get(kind, at)) is not None:
                if t.region != getattr(provider, "region", t.region):  # Azure's stream cannot change its region:
                    # it ends, the next one runs
                    self._spawn(self._failed(kind, provider, ProviderError("region_changed")))
                else:
                    provider.renew(t)  # Azure keeps its token; a single-use one is not renewed

    # --- the conversation

    def _spawn(self, coro, closing: bool = False) -> None:
        task = asyncio.create_task(coro)
        (self.closing if closing else self.tasks).add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        self.closing.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("voice task failed", exc_info=task.exception())

    def _close(self, provider) -> None:
        self._spawn(provider.close(), closing=True)

    def _open(self, message: TalkStart) -> None:
        if self.talk is not None:
            self._end()
        self.talk, self.opened = message, int(self.wall() * 1000)
        if message.call_id:
            self.on_call(message.call_id)
        try:
            self.vad.reset()  # loads Silero at the first conversation: fails on a device without it (python -m clark.device models)
        except Exception:
            log.exception("voice activity detection did not start")
            self._ended("error")
            return
        kept = self.early.take(
            lambda pcm: self._frame(pcm) if self.talk is message else None,
            lambda: self._ended("mic") if self.talk is message else None,
        )
        if kept is None:  # else the Copilot key opened the microphone: taken over, no second open
            try:
                self.mic.start(self._frame, lambda: self._ended("mic"))
            except Exception:
                log.exception("the microphone did not open")
                self._ended("mic")
                return
        self._duck("down")
        for pcm in kept or ():  # what was said since the key, before any live frame
            self._frame(pcm)
        self._spawn(self._start("stt", 0, ask=True))
        self._spawn(self._start("tts", 0, ask=True))
        self._changed()

    def _ended(self, reason: Literal["mic", "error"]) -> None:
        if self.talk is not None:
            self.send(TalkEnded(conversation_id=self.talk.conversation_id, reason=reason))
            self._end()

    def _end(self) -> None:
        """Closes everything of the conversation; synchronous, so a task of it may call it."""
        self.early.drop("a conversation ended")  # a TalkStart that failed before taking it over
        self.mic.stop()
        self.player.stop()
        for task in list(self.tasks):
            if task is not asyncio.current_task():
                task.cancel()
        for provider in (self.stt, self.tts):
            if provider is not None:
                self._close(provider)
        call = self.talk is not None and self.talk.call_id is not None
        self.talk = None
        self._reset()
        self._duck("up")
        self._changed()
        if call:  # last: a failing toast never leaves the talk open or the audio ducked
            try:
                self.on_call(None)
            except Exception:
                log.exception("the call's end was not shown")

    def _duck(self, way: str) -> None:
        """In the background and never cancelled by `_end`: the Ducker cancels its own running fade."""
        if self.ducker is not None:
            self._spawn(getattr(self.ducker, way)(), closing=True)

    def _talk_id(self) -> UUID:
        assert self.talk is not None, "a conversation is open"
        return self.talk.conversation_id

    def _entries(self, kind: Kind) -> list[ProviderEntry]:
        assert self.talk is not None, "a conversation is open"
        return self.talk.stt if kind == "stt" else self.talk.tts

    async def _start(self, kind: Kind, first: int, ask: bool = False) -> None:
        """The first usable entry from `first` on; `ask` (at `TalkStart`): a token missing or within
        TOKEN_MARGIN_SECONDS of expiry is asked for and waited on (D-CX). STT with none left ends the conversation;
        TTS with none left speaks nothing (its spans stay unheard and count as reports)."""
        talk, entries = self.talk, self._entries(kind)
        for i in range(first, len(entries)):
            entry = entries[i]
            if entry.provider == "local":
                self._use(kind, i, None)
                return
            t = self.tokens.get(kind, i, TOKEN_MARGIN_SECONDS if ask else 0)
            if t is None and ask and entry.provider != "system":  # Windows speech needs no token
                t = await self.tokens.ask(kind, i)
            if t is None and entry.provider != "system":
                self.problems.note(kind, i, f"voice.{kind} entry {i + 1} ({entry.provider}): no token")
                continue
            provider = self._stt_client(entry) if kind == "stt" else self.tts_classes[entry.provider](entry)
            if provider.single_use:  # spent by this connection whatever comes of it
                self.tokens.drop(kind, i)
            try:
                await provider.start(t)
            except asyncio.CancelledError:  # ended while connecting: what it opened (a microphone) must not stay
                self._close(provider)
                raise
            except Exception as e:  # noqa: BLE001 - any failure to connect skips the entry
                self._close(provider)  # whatever it opened before it failed
                self._refused(kind, i, entry, e)
                continue
            if self.talk is not talk:  # ended while connecting
                await provider.close()
                return
            self._use(kind, i, provider)
            return
        if kind == "stt":
            self.problems.note(kind, None, "no voice.stt entry is usable; the conversation ends")
            self._ended("error")
        else:
            self.problems.note(kind, None, "no voice.tts entry is usable; Clark's answers stay in the chat")
            self.tts_ready.set()

    def _stt_client(self, entry: ProviderEntry):
        """An STT client whose events count only while it is the one in use (a failed one may still send some)."""
        box: list = []
        provider = self.stt_classes[entry.provider](
            entry,
            lambda text: self._partial(box, text),
            lambda text: self._final(box, text),
            lambda e: self._spawn(self._failed("stt", box[0], e)),
        )
        box.append(provider)
        return provider

    def _use(self, kind: Kind, i: int, provider) -> None:
        if kind == "stt":
            self.stt, self.stt_at, self.local_stt = provider, i, provider is None
            for pcm in self.turn.utterance or []:  # what the owner said since the onset, to the provider taking over
                self._upstream(pcm)
            if self.local_stt:
                self.turn.utterance = None
            if self.muted and provider is not None and provider.name == "system":  # it took over while muted
                self._spawn(self._hear(provider))
        else:
            if i != self.tts_at:  # `voice` sends `say` or `say_local` by the entry in use
                self.send(TtsUsing(conversation_id=self._talk_id(), index=i))
            self.tts, self.tts_at = provider, i
            self.tts_ready.set()
        self.problems.works(kind, i, self._entries(kind)[i])
        self._changed()

    def _refused(self, kind: Kind, i: int, entry: ProviderEntry, e: Exception) -> None:
        self.problems.failed(kind, i, entry, e)
        if isinstance(e, ProviderError) and e.refused:
            self.tokens.drop(kind, i)

    async def _failed(self, kind: Kind, provider, e: ProviderError, again: bool = False) -> None:
        """A provider in use failed: the next entry takes over (never the same one again). A sentence
        it was saying that partly played is complete with that part, whether or not the closed provider ever ends it.
        `again`: it only closed for idleness, so its own entry is opened again, on a new token."""
        async with self.switching:
            current = self.stt if kind == "stt" else self.tts
            if current is not provider or self.talk is None:
                return  # already replaced
            at = self.stt_at if kind == "stt" else self.tts_at
            if not again:
                self._refused(kind, at, self._entries(kind)[at], e)
            if kind == "stt":
                self.stt = None
                self._changed()  # a fallback starts: connecting
            else:
                self.tts = None
                self.tts_ready.clear()
                self.playback.provider_failed(provider)
            self._close(provider)
            await self._start(kind, at if again else at + 1, ask=again)
            self.playback.pump()
            self._changed()

    # --- the microphone and STT

    def _upstream(self, pcm: bytes) -> None:
        if self.local_stt:
            self.send(BinaryFrame.pack(BinaryFrame.MIC, self.mic_seq & 0xFFFFFFFF, pcm))
            self.mic_seq += 1
        elif self.stt is not None:
            self.stt.feed(pcm)

    def _frame(self, pcm: bytes) -> None:
        if self.talk is None:
            return
        if self.muted:
            pcm = bytes(len(pcm))
        if not self.playback.speaking:
            self._level(pcm)
        self._upstream(pcm)
        change = self.turn.frame(pcm, keep=not self.local_stt)
        if change == "onset":
            self.send(SpeechStarted(conversation_id=self.talk.conversation_id))
            if self.playback.sentences and self.earphones():
                self.playback.pause()
        elif change == "pause":
            self.send(SpeechEnded(conversation_id=self.talk.conversation_id))
            if self.local_stt:  # `voice` decides the end of the turn; the last speech is the device's best clock
                self.playback.speech_end = self.turn.last_speech
            if self.playback.paused and not self.turn.word:  # a cough: Clark goes on from the sentence start
                self.playback.resume()
        self._changed()

    def _partial(self, box: list, text: str) -> None:
        if not box or box[0] is not self.stt:
            return
        if not has_word(text):
            return
        self.turn.word = True
        if self.playback.sentences:
            self.send(CutIn(conversation_id=self._talk_id()))
            self._stop_playback()
            self._changed()

    def _final(self, box: list, text: str) -> None:
        if not box or box[0] is not self.stt:
            return
        self.turn.final()
        if has_word(text):
            self.playback.speech_end = self.turn.last_speech
            self.send(
                Utterance(
                    conversation_id=self._talk_id(),
                    text=text,
                    provider=box[0].name,
                    marks={"final": round((self.clock() - self.turn.last_speech) * 1000)},
                )
            )

    # --- TTS and playback

    async def _speak(self, seq: int, text: str) -> None:
        sentence = self.playback.sentences[seq]
        while True:
            await self.tts_ready.wait()
            tts = self.tts
            if self.playback.sentences.get(seq) is not sentence:
                return  # cut, or its conversation ended
            if tts is None:  # no entry left, or `local`, whose sound only `voice` makes: dropped, never said
                sentence.failed = sentence.complete = True
                self.playback.pump()
                return
            sentence.speaking = tts
            try:
                async for chunk in tts.say(seq, text):
                    if self.playback.sentences.get(seq) is not sentence:
                        return  # cut
                    sentence.pcm += chunk.pcm
                    sentence.timings += chunk.timings
                    sentence.tts = tts.name
                    self.playback.pump()
            except Exception as e:  # noqa: BLE001 - the next entry speaks
                error = e if isinstance(e, ProviderError) else ProviderError(type(e).__name__)
                again = error.idle and not sentence.reopened
                sentence.reopened = sentence.reopened or again
                await self._failed("tts", tts, error, again)
                if not sentence.fed:  # nothing of it was played: the next entry says all of it
                    sentence.pcm.clear()
                    sentence.timings.clear()
                    continue
                sentence.failed = True  # a part played before a failure stays a part: never done
            sentence.complete = True
            self.playback.pump()
            return

    def _stop_playback(self) -> None:
        self.playback.stop()
        if self.tts is not None:
            self.tts.cancel()

    def _position(self, seq: int, samples: int, drained: bool) -> None:
        self.playback.position(seq, samples, drained)
        self._changed()
