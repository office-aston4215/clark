"""Turn metrics: one `voice_turns` row per owner utterance in an open conversation, its marks
(milliseconds from the owner's speech end) taken as Clark's answer reaches each step and written in the background, so
the hosted database stays off the sound's path."""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Turn:
    id: int
    speech_end: datetime  # the device's `final` mark taken back from when the utterance arrived
    marks: dict[str, int]
    tts: str | None = None
    writing: asyncio.Lock = field(default_factory=asyncio.Lock)  # its writes in order: the last one has every mark


def since(start: datetime, now: datetime) -> int:
    return round((now - start).total_seconds() * 1000)


class Turns:
    def __init__(self, db, clock: Callable[[], datetime], spawn: Callable[[Coroutine, str], None]):
        self.db, self.clock, self.spawn = db, clock, spawn
        self.open: dict[str, Turn] = {}  # owner message id -> its turn, while its conversation is open

    async def start(
        self, conversation_id: str, message_id: str, provider: str, marks: dict[str, int], speech_end: datetime
    ) -> Turn:
        """The turn's row; the caller keeps the turn in `open` while its conversation is still open."""
        row = await self.db.insert(
            "voice_turns",
            {"conversation_id": conversation_id, "message_id": message_id, "stt": provider, "marks": marks},
        )
        return Turn(row["id"], speech_end, marks)

    def mark(self, reply_to: str | None, name: str, value: int | None = None, tts: str | None = None) -> None:
        """A mark of the turn `reply_to` answers, once, taken now unless `value` is given; `tts` (the provider that
        played the first sound) goes into the same update."""
        turn = self.open.get(reply_to or "")
        if turn is None or name in turn.marks:
            return
        turn.marks[name] = since(turn.speech_end, self.clock()) if value is None else value
        turn.tts = tts or turn.tts
        self.spawn(self._write(turn), "a voice_turns mark")

    async def _write(self, turn: Turn) -> None:
        async with turn.writing:  # in order, each with the marks as they are then: the last write has them all
            values = {"marks": dict(turn.marks)} | ({"tts": turn.tts} if turn.tts else {})
            await self.db.update("voice_turns", values, id=turn.id)
