"""The `voice` process on 127.0.0.1:VOICE_PORT; its connections are `listener.py`.

`Voice` decides when the one conversation opens and closes and where it is heard, and routes what the devices and Core
send. Each part holds its own state:
- the connections `links.Links`, fresh provider tokens `token_rounds.TokenRounds`;
- the open conversation and its silence clock `conversation.Conversations`, its rows `conversation_rows`, a call's
  rows `calls.CallRows`;
- the device it is heard on `device_choice.DeviceChoice`, the watch it was asked for on `asker.Asker`;
- the owner's words `owner_speech.OwnerSpeech` (local STT: `local_stt`), Clark's spans, the cut-in and the `unheard`
  marks `clark_speech.ClarkSpeech` (`speech.Speaker`, `heard`, `local_tts`), the turn metrics `turns.Turns`;
- the providers in use and what the keys' budgets count for them `entries_in_use.EntriesInUse`.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel

from clark.common.websocket_logging import quiet_alive
from clark.kernel import proc, voice_gate
from clark.kernel.live import watch
from clark.protocol.contracts import (
    About,
    BinaryFrame,
    CallAnswer,
    CallDecline,
    CallHangup,
    CutIn,
    Heard,
    ProviderFailed,
    Say,
    SpeechEnded,
    SpeechStarted,
    TalkEnd,
    TalkEnded,
    TalkStart,
    TalkWanted,
    TokensWanted,
    TtsUsing,
    Utterance,
)
from clark.protocol.voice_link import (
    VOICE_PORT,
    CoreSpan,
    CoreStop,
    CoreTurn,
    VoiceCall,
    VoiceState,
)
from clark.voice.asker import Asker
from clark.voice.calls import DROPPED, CallRows
from clark.voice.clark_speech import ClarkSpeech
from clark.voice.conversation import CONVERSATION_SILENCE_SECONDS, Conversations
from clark.voice.conversation_rows import ConversationRows
from clark.voice.device_choice import DeviceChoice
from clark.voice.entries_in_use import EntriesInUse
from clark.voice.links import Links
from clark.voice.listener import listen
from clark.voice.local_stt import Final, LocalStt, Onset, Word
from clark.voice.local_tts import LocalTts
from clark.voice.owner_speech import OwnerSpeech
from clark.voice.token_rounds import TokenRounds
from clark.voice.turns import Turns

log = logging.getLogger(__name__)

HOST = "127.0.0.1"  # never published through the tunnel (D-AU)
SILENCE_CHECK_SECONDS = 1  # how often the silence clock is read; it only paces the close


class Voice:
    def __init__(
        self,
        db,
        *,
        local_stt: LocalStt | None = None,
        local_tts: LocalTts | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.db, self.clock = db, clock
        self.conv = Conversations()
        self.links = Links(db)
        self.asker = Asker(self.links)
        self.closed: tuple[str, str] | None = None  # (conversation_id, device_id) of the conversation that closed last
        self.call_id: str | None = None  # the call the open conversation is
        # Its `call_end` was asked for: the spans sounding then (Core's goodbye) end before it closes; None = not asked.
        self.ending: set[str] | None = None
        self.core_id: str | None = None  # Core's agent id, read once
        self.tasks: set[asyncio.Task] = set()  # background work (turn marks, token rounds), referenced until done
        # Opening and closing, and a voice report's choice of conversation, one at a time: a talk request and a report
        # must not open two conversations, nor a report move the owner's new one. Held by the callers of _open/_close.
        self.lock = asyncio.Lock()
        self.rows = ConversationRows(db, self._core)
        self.call_rows = CallRows(db, self._core)
        self.turns = Turns(db, clock, self._spawn)
        self.owner = OwnerSpeech(
            db,
            self.conv,
            clock,
            self.turns,
            local_stt,
            core=self._core,
            to_core=self.links.to_core,
            spawn=self._spawn,
        )
        self.speech = ClarkSpeech(
            db, self.conv, clock, self.turns, local_tts, to_device=self.links.to_device, to_core=self.links.to_core
        )
        self.tokens = TokenRounds(db, self.links.to_device)
        self.entries = EntriesInUse(db, clock, self.tokens.served, self._spawn)
        self.choice = DeviceChoice(db, clock, self.links.devices)

    def _spawn(self, coro, what: str) -> None:
        async def run():
            try:
                await coro
            except Exception:
                log.exception("voice: %s failed", what)

        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _core(self) -> str:
        if self.core_id is None:
            self.core_id = str((await self.db.core())["id"])
        return self.core_id

    # --- conversations

    async def _state(self) -> VoiceState:
        if self.conv.current is None:
            return VoiceState(open=False, device_name=None)
        return VoiceState(open=True, device_name=await self.links.name(self.conv.current[1]))

    async def _open(self, device_id: str, opened_by: str | None = None, call_id: str | None = None) -> str:
        """TalkStart goes with the tokens the device already holds (it keeps them fresh); a fresh round follows in the
        background, so a hung token provider never holds the lock. `opened_by`: the voice report it opens for
        (`ConversationRows.opener`). `call_id`: the answered call this conversation is (silence nudges
        instead of closing)."""
        if self.conv.current is not None:
            await self._close("moved")
        # The owner waits on every round trip here, so the settings are read during the update. The update is awaited
        # whatever comes of them: one that outlived this call could close the next conversation.
        reads = asyncio.gather(self.tokens.entries(), self._silence_seconds(call_id is not None))
        reads.add_done_callback(lambda r: r.cancelled() or r.exception())  # read also when the update raises first
        await self.rows.close_left_open()
        (stt, tts), silence = await reads
        conversation_id = str(uuid.uuid4())
        # The row first: a failed insert raises and leaves nothing open. Then `current` is set with no await before
        # the TalkStart send starts, so a span placed without the lock (`_place`) never reaches the device ahead of it.
        await self.rows.insert(conversation_id, device_id, call_id, opened_by)
        self.conv.open(device_id, self.clock(), conversation_id, call=call_id is not None, silence_seconds=silence)
        self.call_id, self.ending = call_id, None
        self.owner.reset()
        self.speech.open(lambda message: self._speak(device_id, message))
        self.entries.open(stt, tts)
        await self.links.to_device(
            device_id,
            TalkStart(
                conversation_id=uuid.UUID(conversation_id),
                stt=[e.for_device() for e in stt],
                tts=[e.for_device(tts=True) for e in tts],
                call_id=uuid.UUID(call_id) if call_id else None,
            ),
        )
        self._spawn(self.tokens.round(device_id), "a token round")
        log.info("conversation %s opened on device %s", conversation_id, device_id)
        await self.links.to_core(await self._state())
        return conversation_id

    async def _silence_seconds(self, call: bool) -> float:
        return await self.db.setting("call.silence_seconds") if call else CONVERSATION_SILENCE_SECONDS

    async def _speak(self, device_id: str, message: BaseModel | bytes) -> None:
        """What the speaker sends. A sentence the device says with ElevenLabs is counted when it goes out, as it is
        billed."""
        key = None  # read before the send: the talk may move while it waits
        if isinstance(message, Say) and device_id in self.links.devices:
            key = self.entries.speech_key(device_id)
        await self.links.to_device(device_id, message)
        if key and isinstance(message, Say):
            self.entries.count_speech(key, len(message.text))

    async def _close(self, reason: str) -> None:
        """Closes the open conversation; every span not wholly heard and not cut by the owner is `unheard`. A call the
        owner hangs up (or moves) while Clark speaks is a cut-in: its spans are cut at what was heard, and a cut report
        is not retried."""
        if self.conv.current is None:
            return
        if self.call_id and reason in ("owner", "moved"):
            await self.speech.cut_in()
        conversation_id, device_id = self.conv.current
        self.entries.count_hearing(device_id)
        self.closed, self.asker.came_from = self.conv.current, None
        call_id, self.call_id, self.ending = self.call_id, None, None
        self.conv.close()
        self.owner.reset()
        self.speech.close()
        await self.links.to_device(device_id, TalkEnd(conversation_id=uuid.UUID(conversation_id)))
        await self.asker.end(conversation_id)
        # The marks come before `closed_at`: the report ladder reads a span of a closed conversation as heard unless
        # it is marked. A failed update is kept and tried again (`tick`); the conversation is closed here all the same.
        await self.speech.mark()
        # A call that ends (not a drop) ends before `closed_at`: the ladder reads a closed conversation's reports only
        # then, and must not find their call still live (it would send them back to the call, which rings again).
        dropped = reason in DROPPED
        if call_id and not dropped:
            await self.call_rows.end(call_id, reason)
        await self.rows.close(conversation_id, reason)
        log.info("conversation %s closed (%s)", conversation_id, reason)
        if call_id and dropped:
            await self.call_rows.end(call_id, reason)
        await self.links.to_core(await self._state())

    async def requests(self) -> None:
        """Every unhandled talk request, oldest first (a full read: the catch-up and every wake). Each is handled once:
        `result` says what came of a start, and op `talk`, which waits for it, tells the owner."""
        for r in await self.db.select("talk_requests", order="created_at", is_null=("handled_at",)):
            result = None
            try:
                if r["action"] == "end":
                    async with self.lock:
                        await self._close("owner")
                elif r["device_id"] in self.links.devices:
                    await self._talk(r["device_id"], About.model_validate(r["about"]) if r.get("about") else None)
                    result = "opened"
                else:
                    result = "offline"
            except Exception:
                log.exception("talk request %s failed", r["id"])
                result = "failed"
            try:
                await self.db.update("talk_requests", {"handled_at": "now", "result": result}, id=r["id"])
            except Exception:  # left unhandled: the next wake reads it again; later requests go on
                log.exception("talk request %s not marked", r["id"])

    async def calls(self) -> None:
        """A full read of the calls `voice` acts on (the catch-up and every wake): the open call's end request (closed
        once Core's goodbye is said) or its end elsewhere (stop, cancel), and a connected call with no conversation
        here (`voice` restarted, or a write failed), which is dropped so it rings again."""
        async with self.lock:
            if self.call_id is not None:
                rows = await self.db.select("calls", id=self.call_id)
                if not rows or rows[0]["state"] == "ended":
                    # Only these pass through: a database reason never selects the owner (cut) or drop (redial) path.
                    reason = rows[0].get("ended_reason") if rows else None
                    await self._close(
                        reason if reason in ("call_end", "stopped", "cancelled", "declined") else "stopped"
                    )
                elif rows[0]["end_requested_at"] and self.ending is None:
                    self.ending = self.speech.sounding()
                    await self._end_if_said()
            await self.call_rows.drop_strays(self.call_id)

    async def _end_if_said(self) -> None:
        """A requested end closes once the spans sounding at the request are done; spans Core starts after it do not
        hold the call open."""
        if self.ending is not None and not self.ending & self.speech.sounding():
            await self._close("call_end")

    async def _nudge(self) -> None:
        """A long silence on the call: Core is woken to speak, wait, or end it."""
        assert self.call_id is not None and self.conv.silent_since is not None, "a quiet call is open"
        seconds = int((self.clock() - self.conv.silent_since).total_seconds())
        await self.call_rows.nudge(self.call_id, seconds)

    async def tick(self) -> None:
        async with self.lock:
            due = self.conv.due(self.clock())
            if due == "close":
                await self._close("silence")
            elif due == "nudge":
                await self._nudge()
            await self._end_if_said()
            # What a failed write left: the marks (each failure kept), then the closes (a failure raises, kept).
            await self.speech.mark()
            await self.rows.retry()
            await self.call_rows.finish()

    # --- devices

    async def device_connected(self, device_id: str, ws) -> None:
        async with self.lock:  # a new link: the device ended its talk when the old one dropped
            if self.conv.current and self.conv.current[1] == device_id:
                await self._close("dropped")
        old = self.links.devices.get(device_id)
        self.links.devices[device_id] = ws
        async with self.lock:  # the link's drop ended the watch's screen of a talk that goes on elsewhere
            if self.conv.current and device_id == self.asker.id:
                await self._tell_asker(device_id, self.conv.current[1])
        if old is not None and old is not ws:
            await old.close()
        # In the background: a hung token provider never holds the device's messages (answered by position).
        self._spawn(self.tokens.round(device_id), "a token round")

    async def device_gone(self, device_id: str, ws) -> None:
        if self.links.devices.get(device_id) is not ws:
            return  # replaced by a newer connection of the same device
        del self.links.devices[device_id]
        async with self.lock:
            if self.conv.current and self.conv.current[1] == device_id:
                await self._close("dropped")

    def _mine(self, device_id: str, conversation_id) -> bool:
        return self.conv.current is not None and self.conv.current == (str(conversation_id), device_id)

    async def from_device(self, device_id: str, message: BaseModel) -> None:
        if isinstance(message, TokensWanted):
            self._spawn(self.tokens.round(device_id, message), "a token round")
        elif isinstance(message, ProviderFailed):
            await self.entries.failed(await self.links.name(device_id) or device_id, message)
        elif isinstance(message, Utterance):
            # The owner's words are kept also when their conversation has just closed (the silence close crossed
            # them): Core hears them, and with no conversation its answer counts unheard (`_place`).
            if self._mine(device_id, message.conversation_id):
                self.entries.heard_by = message.provider
                await self.owner.words(
                    device_id, message.text, message.provider, message.marks, str(message.conversation_id)
                )
            elif self.closed == (str(message.conversation_id), device_id):
                await self.owner.words(device_id, message.text, message.provider, message.marks, None)
        elif isinstance(message, CutIn):
            if self._mine(device_id, message.conversation_id):
                await self.speech.cut_in()
        elif isinstance(message, SpeechStarted | SpeechEnded):
            if self._mine(device_id, message.conversation_id):
                self.owner.speaking(isinstance(message, SpeechStarted))
                if isinstance(message, SpeechEnded):
                    self.owner.pause()
        elif isinstance(message, Heard):
            self.speech.heard(message)
        elif isinstance(message, TtsUsing):
            if self._mine(device_id, message.conversation_id):
                self.entries.speaking_with(message.index)
        elif isinstance(message, TalkWanted):  # the device asked to talk: a talk request for this device (D-BK amended)
            await self._talk(device_id, message.about)
        elif isinstance(message, TalkEnded):
            async with self.lock:
                current, ended = self.conv.current, str(message.conversation_id)
                if current and device_id == current[1] and ended == self.asker.came_from and message.reason == "owner":
                    await self._close("owner")
                elif current is None or current[0] != ended:
                    pass  # it is over already
                elif device_id == current[1] and message.reason == "mic" and self.asker.id is not None:
                    await self._come_back(self.asker.id)
                elif device_id in (current[1], self.asker.id):
                    await self._close(message.reason)
        elif isinstance(message, CallAnswer):
            await self._answer(device_id, str(message.call_id), message.at)
        elif isinstance(message, CallDecline):
            await self.call_rows.decline(str(message.call_id))
        elif isinstance(message, CallHangup):
            async with self.lock:
                if self.call_id == str(message.call_id):
                    await self._close("owner")

    async def _talk(self, device_id: str, about: About | None) -> None:
        """A conversation on the device, or where its owner hears it (`DeviceChoice.for_talk`); one already open there,
        or asked for here and heard elsewhere, goes on. Core is told what it is about. A failure to tell leaves an
        ordinary conversation."""
        async with self.lock:
            if self.conv.current and device_id in (self.conv.current[1], self.asker.id):
                on = self.conv.current[1]
            else:
                on = await self.choice.for_talk(device_id)
            try:
                if not (self.conv.current and self.conv.current[1] == on):
                    await self._open(on)
            finally:  # also when something failed after the talk opened: the watch must be able to end it
                await self._tell_asker(device_id, on)
            assert self.conv.current is not None
            conversation_id = self.conv.current[0]
        if about is None:
            return
        try:
            if await self.call_rows.about(conversation_id, about):
                await self.links.to_core(VoiceCall())
        except Exception:
            log.exception("Core was not told what conversation %s is about", conversation_id)

    async def _tell_asker(self, watch: str, device_id: str) -> None:
        """`watch` asked for a talk heard on `device_id`; nothing to tell when it did not open."""
        if self.conv.current is not None and self.conv.current[1] == device_id:
            await self.asker.tell(watch, self.conv.current, self.call_id)

    async def _come_back(self, asker: str) -> None:
        """The device a talk moved to has no microphone: the talk opens on the watch that asked, whose screen stays. A
        call rings again instead (its rule), and is then answered on the watch: the device is passed over for a
        while."""
        assert self.conv.current is not None, "a moved talk is open"
        conversation_id, device_id = self.conv.current
        self.choice.deaf[device_id] = self.clock()
        if self.call_id is not None or asker not in self.links.devices:
            await self._close("mic")
            return
        self.asker.id = None  # `_close` must not end its screen
        try:
            await self._close("mic")
            await self._open(asker)
        finally:
            if self.conv.current is None:  # nothing opened there: its screen ends after all
                await self.links.to_device(asker, TalkEnd(conversation_id=uuid.UUID(conversation_id)))
            else:
                self.asker.came_from = conversation_id

    async def _answer(self, device_id: str, call_id: str, at: datetime) -> None:
        """The answer that wins (`call_answer`, given the tap time) opens the call's conversation on the device, or
        where its owner hears it (`DeviceChoice.for_talk`), an open one moving aside, and tells Core (it cuts its
        run). One that loses opens nothing. A conversation that fails to open drops the call, so it rings again."""
        async with self.lock:
            if not await self.db.rpc("call_answer", p_call=call_id, p_device=device_id, p_at=at.isoformat()):
                return
            try:
                on = await self.choice.for_talk(device_id)
                conversation_id = await self._open(on, call_id=call_id)
                await self._tell_asker(device_id, on)
                await self.db.update("calls", {"conversation_id": conversation_id}, id=call_id)
            except Exception:
                log.exception("call %s answered on device %s: its conversation did not open", call_id, device_id)
                if self.call_id == call_id:
                    await self._close("dropped")  # drops the call
                else:
                    await self.db.rpc("call_drop", p_call=call_id)
                return
        await self.links.to_core(VoiceCall())

    async def device_audio(self, device_id: str, data: bytes) -> None:
        kind, _, pcm = BinaryFrame.unpack(data)
        if kind != BinaryFrame.MIC or not (self.conv.current and self.conv.current[1] == device_id):
            return
        await self.owner.listen(bytes(pcm), self.speech.speaking, self._local_heard)

    async def _local_heard(self, event: Onset | Word | Final) -> None:
        """Local STT on the open conversation's device."""
        assert self.conv.current is not None, "a feed of a closed conversation is dropped"
        if isinstance(event, Onset):
            self.owner.speaking(True)
        elif isinstance(event, Word):
            await self.speech.cut_in()
        elif isinstance(event, Final):  # the owner stopped; an empty one (a cough) said nothing
            self.owner.speaking(False)
            if event.text:
                self.entries.heard_by = "local"
                conversation_id, device_id = self.conv.current
                await self.owner.words(device_id, event.text, "local", event.marks, conversation_id)

    # --- Core

    async def core_connected(self, ws) -> None:
        old, self.links.core = self.links.core, ws
        if old is not None and old is not ws:  # Core came back before its old link was seen dropping
            await self.speech.core_lost()
            await old.close()
        await self.links.to_core(await self._state())

    async def core_gone(self, ws) -> None:
        if self.links.core is not ws:
            return  # already replaced, and cleaned up then
        self.links.core = None
        await self.speech.core_lost()

    async def from_core(self, message: BaseModel) -> None:
        if isinstance(message, CoreTurn):
            self.conv.core_running(message.running, self.clock())
        elif isinstance(message, CoreSpan):
            await self._span(message)
        elif isinstance(message, CoreStop):  # a typed message interrupted Core: the speech stops as on a cut-in
            await self.speech.cut_in(stop_core=False)

    async def _span(self, piece: CoreSpan) -> None:
        message_id = str(piece.message_id)
        if not piece.start:
            await self.rows.report_exists(message_id)
        if piece.start:
            reply_to = str(piece.reply_to) if piece.reply_to else None
            try:
                placed = await self._place(message_id, reply_to)
            except Exception:  # the gate or the database failed: not spoken, so it counts unheard
                log.exception("voice span %s not placed", message_id)
                self.speech.refused.add(message_id)
                placed = False
            if placed:
                self.speech.start(message_id, reply_to)
        await self.speech.piece(piece, self.entries.local_voice)

    async def _place(self, message_id: str, reply_to: str | None) -> bool:
        """Whether a new span is spoken in the open conversation, opening one for a voice report the gate allows.
        With no conversation, an answer to a typed message is the chat's only (D-BO), and an answer to spoken words
        or a refused report is `unheard` when it ends (in `ClarkSpeech.refused`). The gate is read outside the
        lock; under it a conversation opened meanwhile takes the span."""
        if self.conv.current is not None:
            return True  # no lock (a hung `_open` elsewhere must not stall speech); see `_open` for the order
        gate = None
        while True:
            if self.conv.current is None:
                if reply_to is not None:
                    rows = await self.db.select("messages", id=reply_to)
                    if rows and rows[0].get("spoken"):
                        self.speech.refused.add(message_id)
                    return False
                if gate is None:
                    gate = await voice_gate.eligible(self.db, self.clock())
            async with self.lock:
                if self.conv.current is not None:
                    return True
                if gate is None:
                    continue  # it closed while the lock was awaited: decide again
                ok, why = gate
                if ok and (device_id := await self.choice.for_report()) is not None:
                    try:
                        await self._open(device_id, opened_by=message_id)
                        return True
                    except Exception:  # no conversation row: nothing opened; the report counts unheard
                        log.exception("voice report not spoken: its conversation did not open")
                else:
                    log.info("voice report not spoken: %s", why if not ok else "its device is not connected to voice")
                self.speech.refused.add(message_id)
                return False


async def serve(
    db,
    host: str = HOST,
    port: int = VOICE_PORT,
    *,
    local_stt: LocalStt | None = None,
    local_tts: LocalTts | None = None,
) -> None:
    voice = Voice(db, local_stt=local_stt, local_tts=local_tts)
    await voice.rows.recover()
    logging.getLogger("websockets.server").addFilter(quiet_alive)

    async def follow(table: str, read: Callable[[], Awaitable[None]]) -> None:
        async for _ in watch(db, table, None):
            try:
                await read()
            except Exception:  # DB down: the next wake reads again
                log.exception("reading %s failed", table)

    async def follow_compute() -> None:
        """Setting `compute` changed (or the safety read): a local model on another device is loaded at once, not
        in the next turn; the calls themselves never read the setting."""
        async for _ in watch(db, "settings", "key=eq.compute"):
            for model in (local_stt, local_tts):
                try:
                    if model is not None:
                        await model.load()
                except Exception:  # the old model is gone: the next call loads it, the next wake tries again
                    log.exception("loading a local voice model on its assigned device failed")

    async def silence() -> None:
        while True:
            await asyncio.sleep(SILENCE_CHECK_SECONDS)
            try:
                await voice.tick()
            except Exception:
                log.exception("silence close failed")

    async with listen(voice, host, port) as server:
        bound = next(iter(server.sockets)).getsockname()[1]
        async with asyncio.TaskGroup() as tg:
            tg.create_task(follow("talk_requests", voice.requests))
            tg.create_task(follow("calls", voice.calls))
            tg.create_task(follow_compute())
            tg.create_task(silence())
            tg.create_task(proc.self_probe("voice", [f"http://{host}:{bound}/alive"]))
