"""The ingest folder's one cleanup: a file there this old is a parse cache entry past its use or what a killed
process left (a live parse or download is young; parsing deletes its own files)."""

import contextlib
import time
from collections.abc import Callable
from pathlib import Path

from clark.documents.parse import INGEST_DIR

INGEST_KEEP_SECONDS = 3600


def prune_ingest(folder: Path = INGEST_DIR, now: Callable[[], float] = time.time) -> int:
    """Removes the files older than INGEST_KEEP_SECONDS; returns how many."""
    gone = 0
    if folder.is_dir():
        for path in folder.iterdir():
            with contextlib.suppress(OSError):
                if path.is_file() and now() - path.stat().st_mtime > INGEST_KEEP_SECONDS:
                    path.unlink()
                    gone += 1
    return gone
