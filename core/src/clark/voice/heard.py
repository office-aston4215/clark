"""What the owner heard of Clark's spans: each span's sentences, the characters of each the
device played, and the `unheard` mark of a span that was not wholly heard when its conversation ended."""

import logging
from dataclasses import dataclass, field

from clark.protocol.contracts import Heard
from clark.voice.sentences import Splitter

log = logging.getLogger(__name__)


@dataclass
class Span:
    """One Core [Conversation] span being spoken; offsets are characters of the span's text (its row's body)."""

    message_id: str
    reply_to: str | None
    text: str = ""
    splitter: Splitter = field(default_factory=lambda: Splitter(first_clause=True))
    sentences: dict[int, tuple[int, int]] = field(default_factory=dict)  # seq -> (start, end)
    heard: dict[int, int] = field(default_factory=dict)  # seq -> characters of it played
    settled: set[int] = field(default_factory=set)  # sentences the device finished or dropped: no more sound
    ended: bool = False
    cut: bool = False

    def heard_chars(self) -> int:
        """Characters heard from the start: whole sentences, then the part of the first one not finished."""
        at = 0
        for seq, (start, end) in sorted(self.sentences.items()):
            got = self.heard.get(seq, 0)
            if got < end - start:
                return start + got if got else at
            at = end
        return at

    def wholly_heard(self) -> bool:
        return self.ended and all(self.heard.get(s, 0) >= e - b for s, (b, e) in self.sentences.items())

    def sounding(self) -> bool:
        """Clark may still be heard: not cut, and not ended or a sentence not settled. A sentence dropped unheard is
        settled too, so the silence clock never waits on it; what was heard is `wholly_heard`'s question."""
        return not self.cut and not (self.ended and self.settled >= self.sentences.keys())

    def played(self, message: Heard) -> bool:
        """The device's report on one of its sentences; False when the sentence is not this span's."""
        if message.seq not in self.sentences:
            return False
        start, end = self.sentences[message.seq]
        got = end - start if message.chars is None else max(self.heard.get(message.seq, 0), message.chars)
        self.heard[message.seq] = got
        if message.settled:
            self.settled.add(message.seq)
        return True


async def mark_unheard(db, ids: set[str]) -> None:
    """Each span id is marked `unheard`; one whose update fails stays in `ids` for the next try."""
    for message_id in list(ids):
        try:
            await db.update("message_delivery", {"unheard": True}, message_id=message_id)
        except Exception:
            log.exception("unheard span %s not marked", message_id)
        else:
            ids.discard(message_id)
