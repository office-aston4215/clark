"""The provider tokens this device holds for a voice conversation, by entry position. The rules,
which the Android app keeps too (contracts/device/token_cases.json):
- `voice` answers by position. A `Tokens` with `answers` answers a `TokensWanted` and changes only the positions it
  names, a None clearing one; one without is a full round (it replaces the lists).
- Any token is asked for again TOKEN_MARGIN_SECONDS before it expires, and a spent or refused one is dropped and asked
  for again.
"""

import asyncio
import contextlib
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from clark.protocol.contracts import EntryToken, Tokens, TokensWanted
from clark.protocol.device import TOKEN_MARGIN_SECONDS

Kind = Literal["stt", "tts"]


class ProviderTokens:
    """`send(message)` puts a message on the link (false: not queued, the link is down); `wall`: Unix seconds."""

    def __init__(self, send: Callable[[BaseModel], bool], wall: Callable[[], float]):
        self.send, self.wall = send, wall
        self.held: dict[Kind, list[EntryToken | None]] = {"stt": [], "tts": []}
        self.pending: list[tuple[Kind, int]] = []  # TokensWanted positions not answered yet, oldest first
        self.answered: dict[tuple[Kind, int], asyncio.Event] = {}  # positions a starting entry waits on
        self.changed = asyncio.Event()

    def take(self, message: Tokens) -> None:
        lists: dict[Kind, list] = {"stt": message.stt, "tts": message.tts}
        if message.answers is not None:  # an answer: only the positions it names change
            answers: tuple[tuple[Kind, list[int]], ...] = (("stt", message.answers.stt), ("tts", message.answers.tts))
            for kind, positions in answers:
                held = self.held[kind]
                for i in positions:
                    if i >= len(held):  # asked before the first full round came
                        held += [None] * (i + 1 - len(held))
                    held[i] = lists[kind][i] if i < len(lists[kind]) else None
                    if (kind, i) in self.pending:
                        self.pending.remove((kind, i))
                    self._release([(kind, i)])
        else:  # a full round (on connect, after TalkStart); answers still in flight keep their places
            self.held = {kind: list(new) for kind, new in lists.items()}
            self._release(list(self.answered))  # every position is fresh: as good as an answer
        self.changed.set()

    def _release(self, positions: list[tuple[Kind, int]]) -> None:
        for key in positions:
            if (answered := self.answered.pop(key, None)) is not None:
                answered.set()

    def link_lost(self) -> None:
        """No answer will come: what was asked for is asked again on the next link."""
        self.pending = []
        self._release(list(self.answered))

    def get(self, kind: Kind, i: int, margin: float = 0) -> EntryToken | None:
        """The token held for position `i`, if it stays valid `margin` seconds more."""
        held = self.held[kind]
        t = held[i] if 0 <= i < len(held) else None
        return t if t is not None and t.expires_at.timestamp() > self.wall() + margin else None

    def _want(self, kind: Kind, i: int) -> None:
        """Pending only when queued: a request dropped while the link is down would wait for an answer that never
        comes, and the position would never be asked for again."""
        wanted = TokensWanted(stt=[i] if kind == "stt" else [], tts=[i] if kind == "tts" else [])
        if (kind, i) not in self.pending and self.send(wanted):
            self.pending.append((kind, i))

    async def ask(self, kind: Kind, i: int) -> EntryToken | None:
        """Asks for position `i` (unless it is asked for already) and waits for the answer, with no bound of ours:
        `voice` answers every request (C-I2). None at once when the link is down."""
        self._want(kind, i)
        if (kind, i) not in self.pending:
            return None
        await self.answered.setdefault((kind, i), asyncio.Event()).wait()
        return self.get(kind, i)

    def drop(self, kind: Kind, i: int) -> None:
        """A spent or refused token: forgotten, and a new one asked for."""
        if i < len(self.held[kind]):
            self.held[kind][i] = None
        self._want(kind, i)

    async def refresh(self) -> None:
        """Runs for the app's life: every held token is asked for again TOKEN_MARGIN_SECONDS before it expires."""
        while True:
            self.changed.clear()
            due: list[tuple[float, Kind, int]] = [
                (t.expires_at.timestamp() - TOKEN_MARGIN_SECONDS, kind, i)
                for kind, held in self.held.items()
                for i, t in enumerate(held)
                if t is not None and (kind, i) not in self.pending
            ]
            now = self.wall()
            for at, kind, i in due:
                if at <= now:
                    self._want(kind, i)
            later = [at - now for at, _, _ in due if at > now]
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), min(later) if later else None)
