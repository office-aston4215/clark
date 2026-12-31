"""Drive transport and document exports shared by ingestion and Agent tools."""

import re

from clark.kernel.google import path_segment

DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
NATIVE = "application/vnd.google-apps."
DOC, SHEET, SLIDES = NATIVE + "document", NATIVE + "spreadsheet", NATIVE + "presentation"
SHEETS_PER_CALL = 20  # titles per values:batchGet, so a big workbook stays under the URL limit

MIME = re.compile(r"[\w.+/-]+")
ALL_DRIVES = {"supportsAllDrives": "true"}
FILE_FIELDS = "id,name,mimeType,modifiedTime,size,parents,webViewLink"
# A 403 that more text would not fix: the export limit and a missing scope are not retried as plain text.
FINAL_REASONS = ("exportSizeLimitExceeded", "insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT")


def file_url(file_id: str, base: str = DRIVE) -> str:
    return f"{base}/files/{path_segment(file_id)}"


async def export_file(api, file_id: str, mime: str) -> str:
    response = await api.fetch("GET", file_url(file_id) + "/export", params={"mimeType": mime, **ALL_DRIVES})
    return response.content.decode("utf-8", "replace")


async def sheet_text(api, file_id: str) -> str:
    meta = await api.call("GET", f"{SHEETS}/{path_segment(file_id)}", params={"fields": "sheets.properties.title"})
    titles = [s["properties"]["title"] for s in meta.get("sheets") or []]
    if not titles:
        return ""
    cell = lambda c: str(c).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
    parts = []
    for i in range(0, len(titles), SHEETS_PER_CALL):
        chunk = titles[i : i + SHEETS_PER_CALL]
        ranges = ["'" + t.replace("'", "''") + "'" for t in chunk]  # a bare quoted title is the whole sheet
        got = await api.call("GET", f"{SHEETS}/{path_segment(file_id)}/values:batchGet", params={"ranges": ranges})
        parts += [
            f"## {t}\n" + "\n".join("\t".join(map(cell, row)) for row in v.get("values") or [])
            for t, v in zip(chunk, got.get("valueRanges") or [], strict=False)
        ]
    return "\n\n".join(parts)
