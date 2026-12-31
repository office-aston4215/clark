"""Ingestion of owner-chosen folders (D-DE). A source (`ingest_sources`) is a folder; each file under it is parsed
(`clark.documents.parse`, in a child process) and written as a document of the owner with the file URI as its `uri`.
`ingest_files.version` ("<mtime_ns>:<size>") says whether a file changed: an unchanged file is never parsed again,
except by Rescan on the Memory page. A vanished file deletes its document; a folder, subfolder or file that cannot be
read changes nothing and is reported (an unplugged drive must not delete its documents). Nothing from a file's text
reaches a
log line or a problem."""

import asyncio
import contextlib
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path

from watchfiles import awatch

from clark.documents.parse import (
    FORMATS,
    UNSUPPORTED,
    parse_text,
)
from clark.kernel.google import api_for
from clark.kernel.live import watch
from clark.memory.worker.ingest_drive import DriveFolders
from clark.memory.worker.ingest_store import Files, Reports, SourceGone, identity_of
from clark.trigger import files

log = logging.getLogger("clark.memory.ingest")


def _file_identities(keys) -> dict[str, str]:
    result = {}
    for key in keys:
        with contextlib.suppress(OSError):
            if identity := identity_of(Path(key)):
                result[key] = identity
    return result


class Ingest:
    def __init__(self, db, parse: Callable[[Path], Awaitable[str]] = parse_text, api_for=api_for):
        self.db, self.parse = db, parse
        self.files, self.reports = Files(db), Reports(db)
        self.drive = DriveFolders(db, self.files, self.reports, parse, api_for)
        self._scanning = asyncio.Lock()  # one scan at a time: the start, the watcher and a rescan never overlap

    async def scan(self, source: dict) -> bool:
        """Brings the source's documents up to date with its folder. False when the folder cannot be read (nothing
        changed, the problem is stored on the source and reported once)."""
        async with self._scanning:
            return await self._scan(source)

    async def _scan(self, source: dict) -> bool:
        root, sid = Path(source["location"]), source["id"]
        unreadable: list[str] = []
        try:  # a link out of the folder is not read
            found = await asyncio.to_thread(files.scan, root, "*", [str(root)], unreadable)
        except OSError as e:
            await self.reports.unreachable(source, f"The folder cannot be read ({type(e).__name__}).", str(root))
            return False
        if unreadable:  # a subfolder or file that cannot be read is kept as it is, never taken for removed
            noun = "path" if len(unreadable) == 1 else "paths"
            await self.reports.unreachable(
                source,
                f"{len(unreadable)} {noun} under the folder cannot be read ({unreadable[0]}); its documents are kept.",
                f"part of {root}",
            )
        else:
            await self.reports.reachable(source)
        known = {row["key"]: row async for row in self.db.scan("ingest_files", key="key", source_id=sid)}
        keys = {str(root / rel): (rel, f"{mtime}:{size}") for rel, (mtime, size) in found.items()}
        # A filesystem identity follows a rename. Ambiguous hard links and unreadable paths never merge.
        identities = await asyncio.to_thread(_file_identities, keys)
        counts = Counter(identities.values())
        for key, identity in identities.items():
            if key in known or counts[identity] != 1:
                continue
            candidates = [
                k
                for k, row in known.items()
                if k not in keys
                and row.get("file_identity") == identity
                and row["version"] == keys[key][1]
                and not files.under(Path(k).relative_to(root).as_posix(), unreadable)
            ]
            if len(candidates) != 1:
                continue
            previous = candidates[0]
            if await self.db.rpc(
                "ingest_move",
                p_source=sid,
                p_old=previous,
                p_key=key,
                p_identity=identity,
                p_version=keys[key][1],
                p_uri=Path(key).as_uri(),
            ):
                known[key] = {**known.pop(previous), "key": key}
        for key, row in known.items():
            if key in keys or files.under(Path(key).relative_to(root).as_posix(), unreadable):
                continue
            await self.files.drop(sid, row)  # vanished
        failed = 0
        for key, (_, version) in keys.items():
            old = known.get(key)
            if old and old["version"] == version:
                failed += bool(old["problem"]) and self._loud(key)
                continue
            problem = await self._read(Path(key), version, sid, old)
            failed += bool(problem) and self._loud(key)
        await self.reports.report(source, failed, str(root))
        return True

    @staticmethod
    def _loud(key: str) -> bool:
        """A file worth telling Core about: a supported format that failed, or .hwp. Other formats (pictures, programs)
        are listed on Memory → Sources but are not a failure of Clark's."""
        suffix = Path(key).suffix.lower()
        return suffix in FORMATS or suffix in UNSUPPORTED

    async def _read(self, path: Path, version: str, source_id: str, old: dict | None) -> str | None:
        """Parses and writes one local file; stores its row. Returns the problem, or None."""

        async def load() -> tuple[str, str, str]:
            return path.stem, await self.parse(path), path.as_uri()

        return await self.files.store(str(path), version, source_id, old, load)

    # ---- following the folders ----

    async def watch_local(self, source: dict) -> None:
        """Scans the folder, then rescans it after a change has been quiet FILE_WATCH_SETTLE_SECONDS (the walker and
        the settle are the file_watch trigger's). Returns only when cancelled; a failing pass is logged and tried again.
        ponytail: a change rescans the whole folder (stat only; unchanged files are not read), a per-path update
        when a folder is large enough for that to matter."""
        root = Path(source["location"])
        while True:
            try:
                if await self.scan(source):
                    await self._follow(source, root)
            except SourceGone:
                return
            except Exception:
                log.exception("ingesting %s failed", root)
            await asyncio.sleep(files.RETRY_SECONDS)

    async def _follow(self, source: dict, root: Path) -> None:
        last = None
        async for changed in awatch(
            root, watch_filter=None, debounce=200, rust_timeout=files.TICK_MS, yield_on_timeout=True, recursive=True
        ):
            if not await asyncio.to_thread(root.is_dir):
                return  # lost: the loop above reports it at its next scan
            now = time.monotonic()
            if changed:
                last = now
            if last is not None and now - last >= files.FILE_WATCH_SETTLE_SECONDS:
                last = None
                if not await self.scan(source):
                    return

    async def run(self) -> None:
        """One task per enabled source; a source that appears, goes, is disabled or is rescanned (its cursor
        changes) is (re)started, which scans it first. A removed source's documents are removed by
        `ingest_source_rm`."""
        tasks: dict[str, tuple[tuple, asyncio.Task]] = {}

        try:
            async for _ in watch(self.db, "ingest_sources", None):
                try:
                    rows = {r["id"]: r for r in await self.db.select("ingest_sources", enabled=True)}
                except Exception:
                    log.exception("reading the ingestion sources failed")
                    continue
                for sid in [s for s, (state, _) in tasks.items() if s not in rows or state != self._state(rows[s])]:
                    tasks.pop(sid)[1].cancel()
                for sid, row in rows.items():
                    if sid not in tasks:
                        tasks[sid] = (self._state(row), asyncio.create_task(self.watch(row)))
        finally:
            for _, task in tasks.values():
                task.cancel()
            await asyncio.gather(*(t for _, t in tasks.values()), return_exceptions=True)

    def watch(self, source: dict):
        return self.drive.watch(source) if source["kind"] == "drive" else self.watch_local(source)

    @staticmethod
    def _state(row: dict) -> tuple:
        return row["location"], (row["cursor"] or {}).get("rescan")
