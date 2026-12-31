"""What the owner says in the open conversation: the microphone frames a device sends for
local STT, whether the owner speaks, the pause Core is told of once, and the owner's words as a message to Core."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

from clark.protocol.voice_link import VoiceOwner, VoicePause
from clark.voice.conversation import Conversations
from clark.voice.local_stt import Final, LocalStt, Onset, Word
from clark.voice.turns import Turns, since


class OwnerSpeech:
    def __init__(
        self,
        db,
        conv: Conversations,
        clock: Callable[[], datetime],
        turns: Turns,
        local_stt: LocalStt | None,
        *,
        core: Callable[[], Awaitable[str]],
        to_core: Callable[[BaseModel], Coroutine[Any, Any, None]],
        spawn: Callable[[Coroutine, str], None],
    ):
        self.db, self.conv, self.clock, self.turns, self.local_stt = db, conv, clock, turns, local_stt
        self.core, self.to_core, self.spawn = core, to_core, spawn  # `core()`: Core's agent id
        if local_stt is not None:
            local_stt.on_pause = self.pause  # LocalStt feeds only the open conversation's device
        self.paused = False  # the owner's current pause was told to Core: one VoicePause per pause
        self.generation = 0  # bumped at every `reset`
        self.feeding = asyncio.Lock()  # one local STT feed at a time, so a reset is seen before the next one

    def reset(self) -> None:
        """At a conversation's open and close: half an utterance never carries from one into the next; a feed still
        running drops its events (`generation`)."""
        self.paused = False
        self.generation += 1
        if self.local_stt is not None:
            self.local_stt.reset()

    def pause(self) -> None:
        """The owner's pause started in the open conversation (a device's `SpeechEnded`, or local STT reaching
        LOCAL_PAUSE_MS, whichever comes first): Core is told once, never waited for."""
        if self.conv.current is not None and not self.paused:
            self.paused = True
            self.spawn(self.to_core(VoicePause()), "a voice_pause")

    def speaking(self, on: bool) -> None:
        self.conv.owner_speaking(on, self.clock())
        if on:
            self.paused = False  # a new pause will come

    async def listen(
        self,
        pcm: bytes,
        clark_speaking: Callable[[], bool],
        heard: Callable[[Onset | Word | Final], Awaitable[None]],
    ) -> None:
        """A microphone frame of the open conversation to local STT; what it made out goes to `heard`, in order."""
        if self.local_stt is None:
            return
        generation = self.generation
        async with self.feeding:
            if generation != self.generation:  # it waited behind a feed while the conversation closed or moved
                return
            events = await self.local_stt.feed(pcm, clark_speaking())
        for event in events:
            if generation != self.generation:  # a reset came meanwhile: the rest belongs to no conversation
                return
            await heard(event)

    async def words(
        self, device_id: str, text: str, provider: str, marks: dict[str, int], conversation_id: str | None
    ) -> None:
        """The owner's words are kept even when the conversation closes meanwhile; so is their turn's row, when they
        came in an open conversation (`conversation_id`)."""
        arrived = self.clock()
        row = await self.db.insert(
            "messages", {"to_agent": await self.core(), "body": text, "spoken": True, "device_id": device_id}
        )
        await self.to_core(VoiceOwner(message_id=row["id"]))
        speech_end = arrived - timedelta(milliseconds=marks.get("final", 0))
        turn_marks = {**marks, "core_signalled": since(speech_end, self.clock())}
        if conversation_id is None:
            return
        turn = await self.turns.start(conversation_id, row["id"], provider, turn_marks, speech_end)
        if self.conv.current and self.conv.current[0] == conversation_id:  # its spans are still to be marked
            self.turns.open[row["id"]] = turn
