"""Google Drive folders as ingestion sources: a full listing of the folder's tree, then the changes since."""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from clark.connectors.drive import (
    ALL_DRIVES,
    DOC,
    DRIVE,
    FILE_FIELDS,
    FINAL_REASONS,
    NATIVE,
    SHEET,
    SLIDES,
    export_file,
    file_url,
    sheet_text,
)
from clark.documents.parse import FORMATS, INGEST_DIR, MIME_FORMATS, UNSUPPORTED, ParseError
from clark.kernel.google import GoogleError, NotEnoughDisk
from clark.memory.worker.ingest_store import Files, Reports, SourceGone

log = logging.getLogger("clark.memory.ingest")

DRIVE_POLL_SECONDS = 3600  # the changes feed is read hourly (and at once by Rescan on the Memory page)
FOLDER = NATIVE + "folder"


def _suffix(f: dict) -> str | None:
    """The parser format of a Drive file (by its type, then its name), or None when there is no parser."""
    mime = f["mimeType"]
    if mime in MIME_FORMATS:
        return MIME_FORMATS[mime]
    ext = Path(f.get("name") or "").suffix.lower()
    if ext in FORMATS or ext in UNSUPPORTED:
        return ext
    return ".txt" if mime.startswith("text/") or mime == "application/json" else None


class DriveFolders:
    def __init__(self, db, files: Files, reports: Reports, parse: Callable[[Path], Awaitable[str]], api_for):
        self.db, self.files, self.reports, self.parse, self.api_for = db, files, reports, parse, api_for
        self.folders: dict[str, set[str]] = {}  # folder ids known to be under the source's folder
        self.outside: dict[str, set[str]] = {}  # folder ids known not to be
        self._scanning = asyncio.Lock()  # one scan at a time, apart from the local sources: a download may take long

    async def scan(self, source: dict, *, full: bool = False) -> bool:
        """Brings a Drive source up to date: a full listing of its folder tree when there is no page token yet (or
        `full`, or the folder cache is empty, or the last pass had a file the database refused: the token moved past
        it), else the changes since the token. False when Google cannot be read (nothing changes, the problem is
        stored on the source and reported once)."""
        async with self._scanning:
            sid, root = source["id"], source["location"]
            try:
                api = self.api_for(source["account"])
                token = (await self._cursor(sid)).get("page_token")
                if full or not token or sid not in self.folders or sid in self.files.refused:
                    self.files.refused.discard(sid)
                    await self._full(api, source)
                else:
                    try:
                        await self._changes(api, source, token)
                    except GoogleError as e:
                        if e.status not in (400, 404, 410):  # an expired token is listed again, not retried
                            raise
                        await self._full(api, source)
            except GoogleError as e:
                await self.reports.unreachable(
                    source, f"Google could not be read ({e.status}).", f"Drive folder {root}"
                )
                return False
            await self.reports.reachable(source)
            return True

    async def _cursor(self, sid: str) -> dict:
        rows = await self.db.select("ingest_sources", id=sid)
        if not rows:
            raise SourceGone
        return rows[0]["cursor"] or {}

    async def _save_token(self, sid: str, token: str) -> None:
        cursor = await self._cursor(sid)  # read now: `rescan` may have been set meanwhile
        now = datetime.now(UTC).isoformat()  # shown as "last checked"
        await self.db.update("ingest_sources", {"cursor": {**cursor, "page_token": token, "checked_at": now}}, id=sid)

    async def _full(self, api, source: dict) -> None:
        sid, root = source["id"], source["location"]
        try:  # a trashed or unreadable folder lists as empty, which must not delete its documents
            meta = await api.call("GET", file_url(root), params={"fields": "id,trashed", **ALL_DRIVES})
        except GoogleError as e:
            if e.status not in (403, 404):
                raise
            meta = {"trashed": True}
        if meta.get("trashed"):
            raise GoogleError("The folder is trashed or not readable.", 404)
        start = (await api.call("GET", f"{DRIVE}/changes/startPageToken", params=ALL_DRIVES))["startPageToken"]
        folders, queue, listed = {root}, [root], {}  # the token is taken first: a change during the listing is seen
        while queue:
            parent = queue.pop().replace("\\", "\\\\").replace("'", "\\'")
            params = {
                "q": f"'{parent}' in parents and trashed = false",
                **ALL_DRIVES,
                "includeItemsFromAllDrives": "true",
                "pageSize": 1000,
                "fields": f"nextPageToken,files({FILE_FIELDS},trashed)",
            }
            async for page in api.pages(f"{DRIVE}/files", params):
                for f in page.get("files") or []:
                    if f["mimeType"] != FOLDER:
                        listed[f["id"]] = f
                    elif f["id"] not in folders:
                        folders.add(f["id"])
                        queue.append(f["id"])
        self.folders[sid], self.outside[sid] = folders, set()
        known = {row["key"]: row async for row in self.db.scan("ingest_files", key="key", source_id=sid)}
        for key, row in known.items():
            if key not in listed:
                await self.files.drop(sid, row)
        failed = 0
        for fid, f in listed.items():
            failed += await self._file(api, sid, f, known.get(fid))
        await self.reports.report(source, failed, f"Drive folder {root}")
        await self._save_token(sid, start)

    async def _changes(self, api, source: dict, token: str) -> None:
        sid = source["id"]
        params = {
            "pageToken": token,
            **ALL_DRIVES,
            "includeItemsFromAllDrives": "true",
            "includeRemoved": "true",
            "pageSize": 1000,
            "fields": f"nextPageToken,newStartPageToken,changes(fileId,removed,file({FILE_FIELDS},trashed))",
        }
        latest: dict[str, dict] = {}
        new_token = token
        async for page in api.pages(f"{DRIVE}/changes", params):
            for change in page.get("changes") or []:
                latest[change["fileId"]] = change  # a later change of the same file wins
            new_token = page.get("newStartPageToken") or new_token
        failed, relist = 0, False
        for fid, change in latest.items():
            f = change.get("file")
            old = next(iter(await self.db.select("ingest_files", source_id=sid, key=fid)), None)
            if change.get("removed") or not f or f.get("trashed"):
                if old:
                    await self.files.drop(sid, old)
                relist = relist or fid in self.folders[sid]  # a removed folder takes its files with it
                continue
            inside = await self._in_tree(api, sid, f.get("parents") or [])
            if f["mimeType"] == FOLDER:
                relist = relist or inside != (fid in self.folders[sid])  # a folder moved in or out: list again
            elif inside:
                failed += await self._file(api, sid, f, old)
            elif old:
                await self.files.drop(sid, old)  # moved out of the folder
        if relist:
            await self._full(api, source)
            return
        await self.reports.report(source, failed, f"Drive folder {source['location']}")
        await self._save_token(sid, new_token)

    async def _in_tree(self, api, sid: str, parents: list[str], seen: tuple[str, ...] = ()) -> bool:
        """Whether one of `parents` is the source's folder or inside it. An unknown folder is fetched once."""
        inside, outside = self.folders[sid], self.outside[sid]
        for parent in parents:
            if parent in inside:
                return True
            if parent in outside or parent in seen:
                continue
            try:
                meta = await api.call("GET", file_url(parent), params={"fields": "id,parents,trashed", **ALL_DRIVES})
            except GoogleError as e:
                if e.status not in (403, 404):
                    raise
                outside.add(parent)  # not readable: not ours
                continue
            if not meta.get("trashed") and await self._in_tree(api, sid, meta.get("parents") or [], (*seen, parent)):
                inside.add(parent)
                return True
            outside.add(parent)
        return False

    async def _file(self, api, sid: str, f: dict, old: dict | None) -> bool:
        """Reads a new or changed file; True when the file has a problem worth telling Core about."""
        version = f"{f.get('modifiedTime')}:{f.get('size') or ''}"
        loud = f["mimeType"].startswith(NATIVE) or bool(_suffix(f))
        name = f.get("name")
        if old and old["version"] == version:
            if old["problem"] and name and old.get("title") != name:
                await self.db.update("ingest_files", {"title": name}, source_id=sid, key=f["id"])
            return bool(old["problem"]) and loud

        async def load() -> tuple[str, str, str]:
            title, text = await self.text(api, f)
            return title, text, f["webViewLink"]

        problem = await self.files.store(f["id"], version, sid, old, load)
        if problem and name:  # the page lists the unreadable files, and a Drive file's key is no name
            await self.db.update("ingest_files", {"title": name}, source_id=sid, key=f["id"])
        return bool(problem) and loud

    async def text(self, api, f: dict) -> tuple[str, str]:
        """(title, text) of a Drive file: Google-native files are exported, others downloaded and parsed."""
        fid, mime, name = f["id"], f["mimeType"], f.get("name") or f["id"]
        try:
            if mime == DOC:
                try:
                    return name, await export_file(api, fid, "text/markdown")
                except GoogleError as e:
                    if e.reason in FINAL_REASONS:
                        raise
                    return name, await export_file(api, fid, "text/plain")
            if mime == SLIDES:
                return name, await export_file(api, fid, "text/plain")
            if mime == SHEET:
                return name, await sheet_text(api, fid)
            if mime.startswith(NATIVE):
                raise ParseError("Google files of this type cannot be read as text.")
            suffix = _suffix(f)
            if not suffix:
                raise ParseError(f"No parser for {Path(name).suffix or 'this kind of'} files.")
            if reason := UNSUPPORTED.get(suffix):
                raise ParseError(reason)
            INGEST_DIR.mkdir(parents=True, exist_ok=True)
            path = INGEST_DIR / f"{secrets.token_hex(8)}{suffix}"
            try:
                # streamed, not in memory
                await api.download(file_url(fid), path, params={"alt": "media", **ALL_DRIVES})
                return name, await self.parse(path)
            except NotEnoughDisk as e:
                raise ParseError(str(e)) from None
            finally:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        except GoogleError as e:
            if e.status in (401, 429) or (e.status or 0) >= 500:
                raise  # the account or Google itself: the whole source is unreachable, not this file
            raise ParseError(f"Google refused to give the file ({e.status}).") from None
        except OSError:  # the page token moves on: a stored problem is listed and retried by a rescan, a skip is not
            raise ParseError("The file could not be saved for reading.") from None

    async def watch(self, source: dict) -> None:
        """Lists the folder at start (a restart or a rescan), then reads the changes feed every DRIVE_POLL_SECONDS.
        Returns only when cancelled or the source is gone; a failing pass is logged and tried again."""
        full = True
        while True:
            try:
                full = not await self.scan(source, full=full)
            except SourceGone:
                return
            except Exception:
                log.exception("ingesting Drive folder %s failed", source["location"])
            await asyncio.sleep(DRIVE_POLL_SECONDS)
