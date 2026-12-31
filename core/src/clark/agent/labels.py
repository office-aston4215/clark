"""Streaming splitter for the ``[Report]`` / ``[Report:high]`` / ``[Report:critical]`` / ``[Conversation]`` labels.

Core streams model text; this routes report spans to chat and conversation
spans to speech as the text arrives.

Rules:
- A marker is recognised only at the start of the stream, after a newline, or
  after a sentence end (``. ! ? 。``) followed by whitespace. Elsewhere the
  same characters are ordinary text.
- Text before the first marker has label ``None`` (internal).
- Whitespace right after a marker (even when it arrives in a later chunk) is
  stripped, so ``"[Report] hi"`` yields ``"hi"``. Whitespace before a marker is
  kept in the previous span.
- A bracket that is not a marker (``[참고]``) stays as text in the current span.
- Text is emitted as soon as it cannot be the start of a marker; only a
  possible marker prefix at a marker-eligible position is held back.
- ``close()`` flushes any held prefix as plain text.
"""

from dataclasses import dataclass, field
from typing import Literal

Label = Literal["report", "report_high", "critical", "conversation"] | None

_MARKERS: dict[str, Label] = {
    "[Report]": "report",
    "[Conversation]": "conversation",
    "[Report:high]": "report_high",
    "[Report:critical]": "critical",
}
# The label as the row stores it: (label, priority). A marker is never a prefix of another, so none needs to win.
ROW_LABEL: dict[str, tuple[str, str | None]] = {
    "report": ("report", None),
    "report_high": ("report", "high"),
    "critical": ("critical", None),
    "conversation": ("conversation", None),
}
_SENTENCE_END = ".!?。"


@dataclass(frozen=True)
class Span:
    label: Label
    text: str
    start: bool = field(default=False, compare=False)  # first text after a marker: a new span begins
    back: int = field(default=0, compare=False)  # characters from this text's start to the end of all text fed


class LabelSplitter:
    def __init__(self) -> None:
        self._label: Label = None
        self._buf = ""
        self._prev = ""  # last two characters already consumed
        self._strip = False  # drop leading whitespace after a marker
        self._start = False  # the next text emitted is the first after a marker

    def _eligible(self, tail: str) -> bool:
        p = tail[-2:]
        return not p or p[-1] == "\n" or (p[-1].isspace() and len(p) > 1 and p[-2] in _SENTENCE_END)

    def _take(self, text: str, back: int, out: list[Span]) -> None:
        """`back`: characters from the end of `text` to the end of all text fed."""
        if self._strip:
            text = text.lstrip()
            if not text:
                return
            self._strip = False
        if text:
            out.append(Span(self._label, text, self._start, back + len(text)))
            self._start = False
            self._prev = (self._prev + text)[-2:]

    def _run(self, final: bool) -> list[Span]:
        out: list[Span] = []
        buf, start, i = self._buf, 0, 0
        while i < len(buf):
            if buf[i] != "[" or not self._eligible(self._prev + buf[start:i]):
                i += 1
                continue
            rest = buf[i:]
            marker = next((m for m in _MARKERS if rest.startswith(m)), None)
            if marker:
                self._take(buf[start:i], len(buf) - i, out)
                self._label, self._strip, self._prev = _MARKERS[marker], True, "\n"
                self._start = True
                i = start = i + len(marker)
            elif not final and any(m.startswith(rest) for m in _MARKERS):
                break  # possible marker prefix: wait for more text
            else:
                i += 1
        self._take(buf[start:i], len(buf) - i, out)
        self._buf = buf[i:]
        return out

    def feed(self, chunk: str) -> list[Span]:
        self._buf += chunk
        return self._run(final=False)

    def close(self) -> list[Span]:
        return self._run(final=True)
