"""Cuts Core's streamed text into sentences for TTS. Pure."""

import re

# A run of terminators or a newline ends a sentence when whitespace follows (`3.5` has none after
# its dot); a run of two or more plain dots ("음... 그래요") is an ellipsis inside a sentence; `。`
# needs no whitespace (CJK text has none).
# Known limit, accepted: abbreviations such as `U.S. ` split.
# With `first_clause`, until the first piece is returned, a run of commas followed by whitespace also ends a piece
# when the piece holds at least FIRST_CLAUSE_MIN letters or digits, so TTS can start on the first clause (2-A).
FIRST_CLAUSE_MIN = 4
# A Korean sentence end as the newest text ("찾아볼게요.") is a sentence at once: its next character may be a tool call
# or the span's last database write away. Not inside an open quote or bracket ('"좋아요."라고'), nor after another
# syllable ("문서.pdf"). A mark that still follows it ("요?" "!") belongs to no sentence and is dropped.
END = re.compile(r"[다요죠까네][.!?…]$")
PAIRS = ("“”", "‘’", "()", "「」", "『』", "《》", "[]")
AFTER_END = ".!?…。\"'”’)」』》]"


def _complete(piece: str) -> bool:
    return (
        bool(END.search(piece))
        and piece.count('"') % 2 == 0
        and all(piece.count(a) <= piece.count(b) for a, b in PAIRS)
    )


class Splitter:
    def __init__(self, first_clause: bool = False) -> None:
        self._buf = ""
        self._first_clause = first_clause  # cleared once any piece has been returned
        self._ended = False  # the last piece ended by END: what still belongs to its mark is dropped

    def feed(self, text: str) -> list[str]:
        """Add a piece; return the sentences it completed. A terminator at the very end of the buffer waits for the next
        character (it may be the start of `3.5`), so it is returned by a later feed or by `close`, unless it is a
        Korean sentence end (`END`)."""
        self._buf += text
        if self._ended:
            self._buf = self._buf.lstrip(AFTER_END)
            self._ended = not self._buf
        out: list[str] = []
        start = 0
        for m in re.finditer(r"[.!?…。]+|\n|[,，、]+", self._buf):
            end = m.end()
            run = m.group()
            if end == len(self._buf):
                break  # undecided: the next piece may continue it
            if run[0] in ",，、":
                if not self._first_clause or not self._buf[end].isspace():
                    continue
                if sum(c.isalnum() for c in self._buf[start:end]) < FIRST_CLAUSE_MIN:
                    continue
            elif not (run[-1] == "。" or self._buf[end].isspace()):
                continue
            elif set(run) == {"."} and len(run) > 1:
                continue  # ellipsis of plain dots
            out.append(self._buf[start:end])
            start = end
            self._first_clause = False
        self._buf = self._buf[start:]
        if _complete(self._buf):
            out.append(self._buf)
            self._buf, self._first_clause, self._ended = "", False, True
        return [s for s in (x.strip() for x in out) if s]

    def close(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []
