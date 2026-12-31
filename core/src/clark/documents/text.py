"""Character-based bounded-memory text paging, fenced for the model."""

from pathlib import Path

from clark.common.files import page
from clark.common.text import fenced


def read_page(path: Path, offset: int, kind: str = "file") -> str:
    text, next_offset = page(path, offset)
    note = "end of file" if next_offset is None else f"next offset: {next_offset}"
    return fenced(kind, text) + f"\n{note}"
