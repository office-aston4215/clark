"""What ingestion writes for any source: a file's document and row (`Files`), and what is wrong with a source, told to
Core once per run of failures (`Reports`). Nothing from a file's text reaches a log line or a problem."""

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from postgrest.exceptions import APIError

from clark.documents.chunking import chunk
from clark.documents.parse import ParseError
from clark.kernel.proc import OncePerRun, core_error

log = logging.getLogger("clark.memory.ingest")

NOT_STORED = "The database refused the file."  # counted as a failure; never stored


class SourceGone(Exception):
    """The source was removed while it was scanned."""


def identity_of(path: Path) -> str | None:
    """The file's filesystem identity, which a rename keeps; None where the filesystem has none."""
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}" if stat.st_ino else None


class Files:
    def __init__(self, db):
        self.db = db
        self.refused: set[str] = set()  # sources with a file the database refused: a Drive one is listed again

    async def store(
        self,
        key: str,
        version: str,
        source_id: str,
        old: dict | None,
        load: Callable[[], Awaitable[tuple[str, str, str]]],
    ) -> str | None:
        """Loads (title, text, uri), writes the document and stores the file row. Returns the problem, or None."""
        payload = {
            "source_id": source_id,
            "key": key,
            "version": version,
            "expected_version": old["version"] if old else None,
        }
        problem = None
        try:
            title, text, uri = await load()
            if not text.strip():
                raise ParseError("The file has no text.")
            payload["document"] = {
                "title": title,
                "uri": uri,
                "chunks": [{"seq": i, "content": c} for i, c in enumerate(chunk(text))],
            }
            if uri.startswith("file:") and (identity := identity_of(Path(key))):
                payload["file_identity"] = identity
        except ParseError as e:
            problem = e.reason
        except OSError as e:  # gone or locked since the listing: the next scan sees what is there
            log.warning("ingest could not open a file (%s)", type(e).__name__)
            return None
        payload["problem"] = problem
        try:
            await self.db.rpc("ingest_store", p=payload)
        except APIError as e:
            if e.code == "23503":
                raise SourceGone from None
            # The database refused this file only: the files after it go on. It stays unknown: a local file is tried
            # again at the next scan, a Drive file at the next pass (a full listing). Never the message: it may quote
            # it.
            log.warning("ingest could not store a file (%s %s)", type(e).__name__, e.code)
            self.refused.add(source_id)
            return NOT_STORED
        return problem

    async def drop(self, sid: str, row: dict) -> None:
        """The file is gone: its document goes, and memory_delete restores what its chunks superseded."""
        if row["document_id"]:
            await self.db.rpc("memory_delete", p_id=row["document_id"])
        await self.db.delete("ingest_files", source_id=sid, key=row["key"])


class Reports:
    def __init__(self, db):
        self.db = db
        self._problems: dict[str, OncePerRun] = {}  # D-R: one report per source and run of failures
        self._unreachable: dict[str, OncePerRun] = {}

    def _once(self, kinds: dict[str, OncePerRun], source: dict) -> OncePerRun:
        return kinds.setdefault(source["id"], OncePerRun())

    async def unreachable(self, source: dict, why: str, where: str) -> None:
        """The source cannot be read: nothing changes, the problem is stored on the source, Core hears once per run."""
        if source.get("problem") != why:
            await self.db.update("ingest_sources", {"problem": why}, id=source["id"])
            source["problem"] = why
        await self._once(self._unreachable, source).failed(
            lambda: core_error(self.db, f"Ingestion cannot reach {where}; its documents are kept.")
        )

    async def reachable(self, source: dict) -> None:
        self._once(self._unreachable, source).ok()
        if source.get("problem"):
            await self.db.update("ingest_sources", {"problem": None}, id=source["id"])
            source["problem"] = None

    async def report(self, source: dict, failed: int, where: str) -> None:
        once = self._once(self._problems, source)
        if failed:
            noun = "file" if failed == 1 else "files"
            await once.failed(
                lambda: core_error(
                    self.db,
                    f"Ingestion could not read {failed} {noun} in {where}; Memory → Sources in the Clark app shows them.",
                )
            )
        else:
            once.ok()
