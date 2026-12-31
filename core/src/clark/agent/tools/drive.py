"""Drive tools for the Google accounts in an Agent's `permissions.google_accounts`, added to `google_tools`.

Same rules as Gmail and Calendar: a refusal comes back as the tool's text, Drive text is fenced (D-AG), no caps (D-Z).
Every Drive v3 call that names a file id carries `supportsAllDrives=true` (a shared-drive file answers 404 without).
Nothing is deleted permanently: `drive_delete` moves to the trash.
"""

import asyncio
import hashlib
import json
import logging
import re
import secrets

from clark.common.files import page_offset as _offset
from clark.common.text import fenced
from clark.connectors.drive import (
    ALL_DRIVES,
    DOC,
    DRIVE,
    FILE_FIELDS,
    FINAL_REASONS,
    MIME,
    NATIVE,
    SHEET,
    SLIDES,
    UPLOAD,
    export_file,
    file_url,
    sheet_text,
)
from clark.connectors.google_schema import account_schema as _schema
from clark.documents import parse
from clark.documents.parse import INGEST_DIR
from clark.documents.text import read_page
from clark.kernel.google import GoogleError, NotEnoughDisk
from clark.kernel.tool_result import ToolResult, failure

log = logging.getLogger(__name__)


def _line(f: dict) -> str:
    return " | ".join(str(f.get(k, "")) for k in ("id", "name", "mimeType", "modifiedTime", "size", "webViewLink"))


async def _search(api, a: dict) -> str | ToolResult:
    q = a["query"] if re.search(r"\btrashed\s*(=|!=)", a["query"]) else f"({a['query']}) and trashed = false"
    params = {
        "q": q,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
        "pageSize": 1000,  # page max
        "fields": f"nextPageToken,files({FILE_FIELDS})",
    }
    lines = [_line(f) async for page in api.pages(f"{DRIVE}/files", params) for f in page.get("files") or []]
    return fenced("drive", "\n".join(lines)) if lines else "No files match."


async def _read(api, a: dict) -> str | ToolResult:
    meta = await api.call("GET", file_url(a["id"]), params={"fields": "mimeType,modifiedTime", **ALL_DRIVES})
    mime = meta.get("mimeType", "")
    if mime == DOC:
        try:
            text = await export_file(api, a["id"], "text/markdown")
        except GoogleError as e:
            if e.reason in FINAL_REASONS:
                raise
            text = await export_file(api, a["id"], "text/plain")
    elif mime == SLIDES:
        text = await export_file(api, a["id"], "text/plain")
    elif mime == SHEET:
        text = await sheet_text(api, a["id"])
    elif mime.startswith("text/") or mime == "application/json" or mime.endswith(("+json", "+xml")):
        response = await api.fetch("GET", file_url(a["id"]), params={"alt": "media", **ALL_DRIVES})
        text = response.content.decode("utf-8", "replace")
    elif suffix := parse.MIME_FORMATS.get(mime):
        try:
            return await _parsed(api, a["id"], suffix, _offset(a), meta.get("modifiedTime"))
        except parse.ParseError as e:
            return failure(f"The file could not be read: {e.reason}", "unsupported_format", effect_state="none")
        except ValueError as e:
            return failure(f"Invalid input: {e}", "invalid_arguments", effect_state="none")
    else:
        no = f"No text extraction for {mime}."
        no = no if MIME.fullmatch(mime) else fenced("drive", no)  # an odd type came from the file's uploader
        return failure(no, "unsupported_format", effect_state="none")
    return fenced("drive", text)


def _page_then_unlink(out, offset: int) -> str:
    """Runs in a thread: the file is closed when the read ends, so the delete cannot fail on Windows."""
    try:
        return read_page(out, offset, "drive")
    finally:
        out.unlink(missing_ok=True)


async def _parsed(api, file_id: str, suffix: str, offset: int, revision: str | None = None) -> str:
    """A binary file, downloaded to a temp file and read by the parser child; the temp file is always deleted.
    Raises ParseError, also for a format with no parser (checked before the download)."""
    if reason := parse.UNSUPPORTED.get(suffix):
        raise parse.ParseError(reason)
    INGEST_DIR.mkdir(parents=True, exist_ok=True)
    cached = None
    if revision:
        key = json.dumps([api.email, file_id, revision, suffix], ensure_ascii=False)
        cached = INGEST_DIR / ("parsed-" + hashlib.sha256(key.encode()).hexdigest() + ".txt")
        if cached.is_file():
            return await asyncio.to_thread(read_page, cached, offset, "drive")
    path = INGEST_DIR / f"{secrets.token_hex(8)}{suffix}"
    out = path.with_name(path.name + ".txt")
    try:
        try:
            # streamed, not in memory
            await api.download(file_url(file_id), path, params={"alt": "media", **ALL_DRIVES})
        except NotEnoughDisk as e:
            raise parse.ParseError(str(e)) from None
        await parse.parse_to_file(path, out)
        if cached is not None:
            out.replace(cached)  # publish only a complete parse; concurrent identical revisions are equivalent
            return await asyncio.to_thread(read_page, cached, offset, "drive")
        return await asyncio.to_thread(_page_then_unlink, out, offset)  # one page, with the next offset
    finally:
        for f in (path, out):  # Clark's own temp files: a plain delete; on Windows a thread may still hold `out`
            try:
                f.unlink(missing_ok=True)
            except OSError:
                log.debug("could not delete %s now", f, exc_info=True)


def _multipart(metadata: dict, content: str, mime: str) -> tuple[bytes, dict]:
    boundary = secrets.token_hex(12)
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
        f"--{boundary}\r\nContent-Type: {mime}; charset=UTF-8\r\n\r\n{content}\r\n--{boundary}--"
    )
    return body.encode(), {"Content-Type": f"multipart/related; boundary={boundary}"}


async def _write(api, a: dict) -> str | ToolResult:
    if bool(a.get("name")) == bool(a.get("id")):
        return failure(
            "Give exactly one of name (create a file) and id (overwrite a file).",
            "invalid_arguments",
            effect_state="none",
        )
    mime = a.get("mime_type") or "text/plain"
    if not MIME.fullmatch(mime):
        return failure(f"Invalid input: mime_type {mime!r}", "invalid_arguments", effect_state="none")
    if a.get("id"):
        meta = await api.call("GET", file_url(a["id"]), params={"fields": "mimeType", **ALL_DRIVES})
        if meta.get("mimeType", "").startswith(NATIVE):
            return failure(
                "drive_write cannot overwrite a Google Docs, Sheets or Slides file.",
                "unsupported_format",
                effect_state="none",
            )
        done = await api.call(
            "PATCH",
            file_url(a["id"], UPLOAD),
            params={"uploadType": "media", "fields": "id,webViewLink", **ALL_DRIVES},
            content=a["content"].encode(),
            headers={"Content-Type": f"{mime}; charset=UTF-8"},
        )
        return f"Updated file {done['id']} {done.get('webViewLink', '')}".rstrip()
    metadata: dict = {"name": a["name"], "mimeType": mime}
    if a.get("folder"):
        metadata["parents"] = [a["folder"]]
    if a.get("_key"):  # D-BQ: a repeat of this create is found by its key instead of made again
        metadata["appProperties"] = {"clark_effect": a["_key"]}
        q = f"appProperties has {{ key='clark_effect' and value='{a['_key']}' }} and trashed = false"
        found = await api.call(
            "GET",
            f"{DRIVE}/files",
            params={"q": q, "fields": "files(id,webViewLink)", **ALL_DRIVES, "includeItemsFromAllDrives": "true"},
        )
        if hit := next(iter(found.get("files") or []), None):
            return (
                f"Already created earlier: file {hit['id']} {hit.get('webViewLink', '')}".rstrip()
                + " (a call with the same arguments ran earlier in this task; change one to create another)"
            )
    content, headers = _multipart(metadata, a["content"], mime)
    made = await api.call(
        "POST",
        f"{UPLOAD}/files",
        params={"uploadType": "multipart", "fields": "id,webViewLink", **ALL_DRIVES},
        content=content,
        headers=headers,
    )
    return f"Created file {made['id']} {made.get('webViewLink', '')}".rstrip()


async def _move(api, a: dict) -> str | ToolResult:
    parents = (await api.call("GET", file_url(a["id"]), params={"fields": "parents", **ALL_DRIVES})).get(
        "parents"
    ) or []
    old = [p for p in parents if p != a["folder"]]  # never remove the target: a repeat must not orphan the file
    if a["folder"] in parents and not old:
        return f"File {a['id']} is already in that folder."
    params = {"addParents": a["folder"], "fields": "id", **ALL_DRIVES} | (
        {"removeParents": ",".join(old)} if old else {}
    )
    await api.call("PATCH", file_url(a["id"]), params=params, json={})
    return f"Moved file {a['id']} to folder {a['folder']}."


async def _delete(api, a: dict) -> str | ToolResult:
    await api.call("PATCH", file_url(a["id"]), params=ALL_DRIVES, json={"trashed": True})
    return "Moved to the Drive trash."


DRIVE_TOOLS = [
    (
        "drive_search",
        (
            "Search Drive with a Drive query (trash excluded); one line per file: id | name | mimeType | "
            "modified | size | link. Examples: name contains 'plan'; fullText contains 'invoice'; '<folder id>' in parents. Escape ' inside a value as \\'."
        ),
        _schema({"query": "Drive query."}),
        _search,
        False,
    ),
    (
        "drive_read",
        "Read a file as text: Google Docs, Sheets (every sheet), Slides, text and JSON files, PDF, Word, PowerPoint, Excel and HWPX files.",
        _schema(
            {"id": "File id."},
            {
                "offset": "Character offset into a PDF, Word, PowerPoint, Excel or HWPX file's text "
                "(default 0); a long text comes in parts and the result gives the next offset."
            },
        ),
        _read,
        False,
    ),
    (
        "drive_write",
        "Create a file (give name) or overwrite a non-Google-format file's content (give id), not both.",
        _schema(
            {"content": "Text content."},
            {
                "name": "Name of a new file.",
                "id": "Id of a file to overwrite.",
                "folder": "Folder id for a new file.",
                "mime_type": "Content type, default text/plain.",
            },
        ),
        _write,
        True,
    ),
    (
        "drive_move",
        "Move a file into a folder (it leaves its current folders).",
        _schema({"id": "File id.", "folder": "Target folder id."}),
        _move,
        True,
    ),
    (
        "drive_delete",
        "Move a file to the Drive trash. Nothing is deleted permanently.",
        _schema({"id": "File id."}),
        _delete,
        True,
    ),
]
