"""Deterministic document chunking shared by ingestion and memory writes."""

import re

# as the memory evaluation measured them (eval/memory/run.py, removed in the 2026-12-27 cleanup; in git history)
CHUNK, OVERLAP = (
    800,
    120,
)
SENTENCE_END = re.compile(r"[.!?。]\s|\n")


def chunk(text: str) -> list[str]:
    """800-character chunks overlapping by 120, cut after a sentence end when one falls in the last 120."""
    out, start = [], 0
    while True:
        end = start + CHUNK
        if end >= len(text):
            out.append(text[start:])
            return out
        ends = [m.end() for m in SENTENCE_END.finditer(text, end - OVERLAP, end)]
        cut = ends[-1] if ends else end
        out.append(text[start:cut])
        start = cut - OVERLAP
