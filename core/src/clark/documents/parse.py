"""Document parsers. A file is parsed by a child process (`python -m clark.documents.parse FILE`; `parse_text` reads a
small text file itself), so a hostile file can hang or crash only the child: the parent kills its tree after
PARSE_STALL_SECONDS without a line and raises ParseError. Child protocol on stdout: `progress <n>` lines, then one
`done` line; or `error <ExceptionType>` and exit 2. Nothing from the file's text reaches an error line or a ParseError
reason. Headings become `# ` lines, sheets `## <name>` with tab-separated rows, slides `## Slide n`; text formats (CSV,
JSON, YAML, XML, logs) are read as they are, never parsed; HTML loses its tags, scripts and styles. Legacy `.hwp`
(binary) has no parser confirmed on this PC (the owner's ruling): it is reported as unsupported."""

import asyncio
import codecs
import logging
import os
import re
import secrets
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

from defusedxml.ElementTree import fromstring

from clark.common.runtime import DATA_ROOT

INGEST_DIR = DATA_ROOT / "runtime" / "ingest"  # Clark's own files while they are parsed: downloads, parser output

# read, not parsed
TEXT_FORMATS = (
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".log",
    ".yaml",
    ".yml",
    ".xml",
)
FORMATS = {*TEXT_FORMATS, ".html", ".htm", ".pdf", ".docx", ".pptx", ".xlsx", ".hwpx"}
MIME_FORMATS = {
    "text/html": ".html",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/hwp+zip": ".hwpx",
    "application/vnd.hancom.hwpx": ".hwpx",
    "application/x-hwp": ".hwp",
    "application/vnd.hancom.hwp": ".hwp",
}
UNSUPPORTED = {".hwp": "Legacy .hwp files are not supported; save the document as .hwpx or .pdf."}
# Memory one parser child may use (a protection against a zip bomb or a sheet claiming millions of cells, not a
# document limit). A real document parses in a fraction of this (openpyxl streams; python-docx/lxml hold roughly
# 10-20x a document's XML, so a 100 MB docx stays near 1 GiB); the child is the only process that can hit it.
PARSE_MEMORY_BYTES = 2 * 1024**3
UNSAFE_XML = {"DTDForbidden", "EntitiesForbidden", "ExternalReferenceForbidden"}  # defusedxml's refusals
TEXT_IN_PROCESS_BYTES = 16 * 1024**2  # parse_text reads a text file up to this size itself; a larger one gets a child
log = logging.getLogger(__name__)
PARSE_STALL_SECONDS = 300  # a child silent this long (no progress line) is killed, not a total time cap


class ParseError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# clark.kernel.proc is imported in the parent's functions, not above: the child runs this module too, and the database
# client that import brings took most of each file's time (1.4 of 1.9 s on 2026-12-29).


def _command(path: Path, out: Path) -> tuple[list[str], dict[str, str]]:
    from clark.kernel.proc import child_python

    python, env = child_python()
    return [python, "-X", "utf8", "-m", "clark.documents.parse", str(path), str(out)], env


async def parse_to_file(path: Path, out: Path) -> None:
    """Parses `path` in the child, which writes the text to `out` (never through the pipe: Clark's own memory does not
    grow with the document). The caller deletes `out`, also after a ParseError."""
    from clark.kernel.proc import kill_on_close_job, kill_tree_async

    suffix = path.suffix.lower()
    if suffix in UNSUPPORTED:
        raise ParseError(UNSUPPORTED[suffix])
    if suffix not in FORMATS:
        raise ParseError(f"No parser for {suffix or 'a file without a suffix'} files.")
    argv, env = _command(path, out)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, **env},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        raise ParseError("The parser could not be started.") from None
    assert proc.stdout
    job = None
    done = False
    error: str | None = None
    try:
        try:
            job = kill_on_close_job(proc.pid, PARSE_MEMORY_BYTES)
        except Exception:  # fail closed: a child that cannot be bounded is not run
            log.exception("could not bound the parser's memory")
            raise ParseError("The parser could not be started.") from None
        try:
            while line := await asyncio.wait_for(proc.stdout.readline(), PARSE_STALL_SECONDS):
                kind, _, rest = line.decode("utf-8", "replace").strip().partition(" ")
                if kind == "done":
                    done = True
                elif kind == "error":
                    error = rest
            await asyncio.wait_for(proc.wait(), PARSE_STALL_SECONDS)
        except TimeoutError:
            raise ParseError("The parser stopped responding and was ended.") from None
        except ValueError:  # a line past the stream limit
            done = False
    finally:
        if proc.returncode is None:
            await kill_tree_async(proc.pid)
        if job is not None:
            job.Close()
    if error == "MemoryError":
        raise ParseError("The file needs more memory than a document should; it may be malformed.")
    if error in UNSAFE_XML:
        raise ParseError("The file declares XML entities or a DOCTYPE, which are refused as unsafe.")
    if error is not None:
        raise ParseError(
            f"The file is damaged or not a valid {suffix} file ({error if error.isidentifier() else 'error'})."
        )
    if not done or proc.returncode != 0:
        raise ParseError("The parser crashed.")


async def parse_text(path: Path) -> str:
    """`parse_to_file` for a caller that wants the whole text: the child's text file lives in INGEST_DIR, never beside
    `path`, and is deleted once it is read. A text format is only decoded, which can neither hang nor grow, so a small
    one needs no child (0.6 s to start, for a note read in a millisecond)."""
    INGEST_DIR.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in TEXT_FORMATS and path.is_file() and path.stat().st_size <= TEXT_IN_PROCESS_BYTES:
        text = await asyncio.to_thread(lambda: next(_text(path)))
        return text.replace("\r\n", "\n").replace("\r", "\n") + "\n"  # as the child's file is read
    out = INGEST_DIR / f"{secrets.token_hex(8)}.txt"
    try:
        await parse_to_file(path, out)
        return await asyncio.to_thread(out.read_text, encoding="utf-8")
    finally:
        out.unlink(missing_ok=True)


# ---- child side ----


def _progress(n: int) -> None:
    print("progress", n, flush=True)


def _cell(c: object) -> str:
    return "" if c is None else str(c).replace("\t", " ").replace("\n", " ")


def _text(path: Path) -> Iterator[str]:
    raw = path.read_bytes()
    bom = ("utf-16",) if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else ()  # exported CSV, logs
    for enc in (*bom, "utf-8-sig", "cp949"):
        try:
            yield raw.decode(enc)
            return
        except UnicodeDecodeError:
            pass
    yield raw.decode("utf-8", "replace")


def _pdf(path: Path) -> Iterator[str]:
    from pypdf import PdfReader

    for i, page in enumerate(PdfReader(path).pages, 1):
        yield (page.extract_text() or "") + "\n"
        _progress(i)


def _docx(path: Path) -> Iterator[str]:
    import docx
    from docx.table import Table

    for i, item in enumerate(docx.Document(str(path)).iter_inner_content(), 1):
        if isinstance(item, Table):
            yield from ("\t".join(_cell(c.text) for c in row.cells) for row in item.rows)
        else:
            style = (item.style.name if item.style is not None else "") or ""
            level = style.removeprefix("Heading ")
            if style == "Title":
                yield f"# {item.text}"
            elif style.startswith("Heading ") and level.isdigit():
                yield f"{'#' * max(1, min(int(level), 6))} {item.text}"
            else:
                yield item.text
        if i % 50 == 0:
            _progress(i)


def _pptx(path: Path) -> Iterator[str]:
    import pptx

    for n, slide in enumerate(pptx.Presentation(str(path)).slides, 1):
        yield f"## Slide {n}"
        for shape in slide.shapes:  # ponytail: shapes inside groups are skipped; recurse when a real deck needs it
            if shape.has_text_frame:
                yield shape.text_frame.text  # pyright: ignore[reportAttributeAccessIssue] - has_text_frame
            elif shape.has_table:  # pyright: ignore[reportAttributeAccessIssue]
                yield from ("\t".join(_cell(c.text) for c in row.cells) for row in shape.table.rows)  # pyright: ignore[reportAttributeAccessIssue]
        _progress(n)


def _xlsx(path: Path) -> Iterator[str]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for n, ws in enumerate(wb.worksheets, 1):
            yield f"## {ws.title}"
            for r, row in enumerate(ws.iter_rows(values_only=True), 1):
                if line := "\t".join(_cell(c) for c in row).rstrip("\t"):  # a sheet claiming 1M x 16k blank cells
                    yield line
                if r % 10_000 == 0:
                    _progress(r)
            _progress(n)
    finally:
        wb.close()


def _own_text(p) -> str:
    """A paragraph's text without the paragraphs inside it (a table's cells sit in the paragraph that holds it): each
    of those is read as its own."""
    out = []
    for child in p:
        kind = child.tag.rpartition("}")[2]
        if kind != "p":
            out.append((child.text or "" if kind == "t" else "") + _own_text(child))
    return "".join(out)


def _hwpx(path: Path) -> Iterator[str]:
    with zipfile.ZipFile(path) as z:
        names = [x for x in z.namelist() if x.startswith("Contents/section") and x.endswith(".xml")]
        # by number: as text, section10 comes before section2
        for n, name in enumerate(sorted(names, key=lambda x: (int(re.sub(r"\D", "", x) or 0), x)), 1):
            root = fromstring(z.read(name), forbid_dtd=True)  # defusedxml: a DOCTYPE or entity is refused
            for p in root.iter():
                if p.tag.rpartition("}")[2] == "p":
                    yield _own_text(p)
            _progress(n)


_BLOCKS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "td",
    "th",
    "title",
    "tr",
    "ul",
}


class _HtmlText(HTMLParser):
    """The text of a page: `script` and `style` dropped, a line break around each block tag."""

    def __init__(self):
        super().__init__()  # convert_charrefs: `&amp;` arrives as `&`
        self.parts: list[str] = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _html(path: Path) -> Iterator[str]:
    page = _HtmlText()
    page.feed(next(_text(path)))
    page.close()
    for line in "".join(page.parts).splitlines():
        if text := " ".join(line.split()):
            yield text


_PARSERS = {
    **dict.fromkeys(TEXT_FORMATS, _text),
    ".html": _html,
    ".htm": _html,
    ".pdf": _pdf,
    ".docx": _docx,
    ".pptx": _pptx,
    ".xlsx": _xlsx,
    ".hwpx": _hwpx,
}


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue] - a TextIOWrapper
    path, out = Path(argv[0]), Path(argv[1])
    try:
        with out.open("w", encoding="utf-8", errors="replace", newline="\n") as f:
            for line in _PARSERS[path.suffix.lower()](path):
                f.write(line + "\n")
    except Exception as e:  # noqa: BLE001 - any parser failure: only the type name is reported, never its message
        print("error", type(e).__name__, flush=True)
        return 2
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
