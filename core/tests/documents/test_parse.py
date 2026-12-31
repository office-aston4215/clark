import subprocess
import sys
import zipfile
from pathlib import Path

import docx
import openpyxl
import pptx
import pytest

from clark.documents import parse

KOREAN = "안녕하세요 클라크"


@pytest.fixture(autouse=True)
def ingest_dir(tmp_path, monkeypatch):
    folder = tmp_path / "ingest"  # never the installation's data folder
    monkeypatch.setattr(parse, "INGEST_DIR", folder)
    return folder


async def test_parse_text_leaves_no_file(tmp_path, ingest_dir):
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    assert await parse.parse_text(tmp_path / "a.txt") == "hello\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt", "ingest"]  # nothing beside the owner's file
    assert list(ingest_dir.iterdir()) == []


async def test_a_small_text_file_reads_the_same_without_a_child(tmp_path, monkeypatch):
    contents = [
        b"a\r\nb\rc\n",
        "\ufeff한글 메모".encode(),
        "한글 메모".encode("cp949"),
        "한글".encode("utf-16"),
        b"\xff\xfe\xfd",
        b"",
    ]
    children = []
    for i, content in enumerate(contents):
        f, out = tmp_path / f"{i}.md", tmp_path / f"{i}.out"
        f.write_bytes(content)
        await parse.parse_to_file(f, out)
        children.append(out.read_text(encoding="utf-8"))
    monkeypatch.setattr(parse, "_command", lambda path, out: (["C:/no/such/python.exe"], {}))
    assert [await parse.parse_text(tmp_path / f"{i}.md") for i in range(len(contents))] == children
    monkeypatch.setattr(parse, "TEXT_IN_PROCESS_BYTES", 3)
    with pytest.raises(parse.ParseError, match="could not be started"):  # a large one still goes to a child
        await parse.parse_text(tmp_path / "0.md")


def test_the_child_does_not_load_the_database_client():
    code = "import sys, clark.documents.parse; print('supabase' in sys.modules)"
    assert (
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
        == "False"
    )


def make_pdf(path: Path, text: str) -> None:
    stream = f"BT /F1 12 Tf 10 50 Td ({text}) Tj ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


def make_docx(path: Path) -> None:
    d = docx.Document()
    d.add_heading("Plan", 1)
    d.add_paragraph(f"body {KOREAN}")
    d.add_heading("Sub", 2)
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "a", "b"
    d.save(str(path))


def make_pptx(path: Path) -> None:
    p = pptx.Presentation()
    for title in ("First", KOREAN):
        s = p.slides.add_slide(p.slide_layouts[5])
        s.shapes.title.text = title  # pyright: ignore[reportOptionalMemberAccess]
    p.save(str(path))


def make_xlsx(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws
    ws.title = "One"
    ws.append(["x", KOREAN])
    wb.create_sheet("Two").append([1, 2])
    wb.save(path)


def make_hwpx(path: Path) -> None:
    ns = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    xml = (
        f'<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="{ns}">'
        f"<hp:p><hp:run><hp:t>{KOREAN}</hp:t></hp:run></hp:p><hp:p><hp:run><hp:t>second</hp:t></hp:run></hp:p>"
        "</hs:sec>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", xml)


def make_txt(path: Path) -> None:
    path.write_text(f"hello {KOREAN}", encoding="utf-8")


def make_html(path: Path) -> None:
    path.write_text(f"<html><body><p>hello {KOREAN}</p></body></html>", encoding="utf-8")


TEXT_SUFFIXES = (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".yaml", ".yml", ".xml")
MAKERS = {
    **dict.fromkeys(TEXT_SUFFIXES, make_txt),
    ".html": make_html,
    ".htm": make_html,
    ".docx": make_docx,
    ".pptx": make_pptx,
    ".xlsx": make_xlsx,
    ".hwpx": make_hwpx,
    ".pdf": lambda p: make_pdf(p, "Hello pdf"),
}


def test_formats_cover_makers():
    assert set(MAKERS) == parse.FORMATS
    assert parse.MIME_FORMATS["application/pdf"] == ".pdf"
    assert parse.MIME_FORMATS["text/html"] == ".html"


@pytest.mark.parametrize("suffix", sorted(MAKERS))
async def test_each_format_gives_text(tmp_path, suffix):
    f = tmp_path / f"doc{suffix}"
    MAKERS[suffix](f)
    got = await parse.parse_text(f)
    assert ("Hello pdf" if suffix == ".pdf" else KOREAN) in got


async def test_docx_headings_marked(tmp_path):
    f = tmp_path / "a.docx"
    make_docx(f)
    text = await parse.parse_text(f)
    assert "# Plan\n" in text and "## Sub\n" in text and "a\tb" in text


async def test_xlsx_every_sheet(tmp_path):
    f = tmp_path / "a.xlsx"
    make_xlsx(f)
    text = await parse.parse_text(f)
    assert f"## One\nx\t{KOREAN}" in text and "## Two\n1\t2" in text


async def test_pptx_slides_marked(tmp_path):
    f = tmp_path / "a.pptx"
    make_pptx(f)
    text = await parse.parse_text(f)
    assert "## Slide 1\nFirst" in text and "## Slide 2" in text


async def test_broken_pdf_is_parse_error_not_crash(tmp_path):
    f = tmp_path / "bad.pdf"
    f.write_bytes(b"%PDF-1.4 SECRET-TEXT not a pdf")
    with pytest.raises(parse.ParseError) as e:
        await parse.parse_text(f)
    assert "SECRET-TEXT" not in e.value.reason and e.value.reason.isascii()


async def test_legacy_hwp_is_reported_unsupported(tmp_path):
    f = tmp_path / "a.hwp"
    f.write_bytes(b"x")
    with pytest.raises(parse.ParseError, match=r"\.hwp"):
        await parse.parse_text(f)


async def test_unknown_suffix_is_parse_error(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"x")
    with pytest.raises(parse.ParseError):
        await parse.parse_text(f)


def fake_child(monkeypatch, code: str):
    monkeypatch.setattr(parse, "_command", lambda path, out: ([sys.executable, "-u", "-c", code, str(out)], {}))


async def test_stalled_child_killed(tmp_path, monkeypatch):
    fake_child(monkeypatch, "import time; time.sleep(60)")
    monkeypatch.setattr(parse, "PARSE_STALL_SECONDS", 1)
    with pytest.raises(parse.ParseError, match="stopped"):
        await parse.parse_text(tmp_path / "a.txt")


async def test_progress_keeps_child_alive(tmp_path, monkeypatch):
    code = (
        "import time, sys\nfor i in range(4):\n print('progress', i); time.sleep(0.7)\n"
        "open(sys.argv[1], 'w').write('done')\nprint('done')"
    )
    fake_child(monkeypatch, code)
    monkeypatch.setattr(parse, "PARSE_STALL_SECONDS", 2)  # also bounds the child's start; all the prints take 2.8 s
    assert await parse.parse_text(tmp_path / "a.txt") == "done"


async def test_crashed_child_is_parse_error(tmp_path, monkeypatch):
    fake_child(monkeypatch, "import os; os._exit(3)")
    with pytest.raises(parse.ParseError, match="crashed"):
        await parse.parse_text(tmp_path / "a.txt")


async def test_garbled_result_is_parse_error(tmp_path, monkeypatch):
    fake_child(monkeypatch, "print('garbled')")
    with pytest.raises(parse.ParseError, match="crashed"):
        await parse.parse_text(tmp_path / "a.txt")


async def test_unstartable_child_is_parse_error(tmp_path, monkeypatch):
    monkeypatch.setattr(parse, "_command", lambda path, out: (["C:/no/such/python.exe"], {}))
    with pytest.raises(parse.ParseError, match="could not be started"):
        await parse.parse_text(tmp_path / "a.txt")


async def test_child_memory_is_bounded(tmp_path, monkeypatch):
    """The job object refuses the child's allocation past PARSE_MEMORY_BYTES (a bomb must not exhaust the PC)."""
    code = (
        "try:\n b = bytearray(1 << 30)\nexcept MemoryError:\n print('error MemoryError'); raise SystemExit(2)\n"
        "print('done')"
    )
    fake_child(monkeypatch, code)
    monkeypatch.setattr(parse, "PARSE_MEMORY_BYTES", 300 * 1024 * 1024)
    with pytest.raises(parse.ParseError, match="more memory"):
        await parse.parse_text(tmp_path / "a.txt")


async def test_text_goes_to_a_file_not_the_pipe(tmp_path):
    f, out = tmp_path / "a.txt", tmp_path / "a.out"
    f.write_text("x" * 3_000_000)  # far past one pipe line
    await parse.parse_to_file(f, out)
    assert out.read_text() == "x" * 3_000_000 + "\n"


async def test_xlsx_blank_rows_are_not_written(tmp_path):
    f = tmp_path / "a.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws
    ws.append([None, None])
    ws.append(["a", None])
    wb.save(f)
    assert await parse.parse_text(f) == "## Sheet\na\n"


async def test_hwpx_doctype_entity_is_refused(tmp_path):
    f = tmp_path / "bomb.hwpx"
    xml = (
        '<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "SECRET-TEXT">]>'
        '<s xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:p><hp:t>&a;</hp:t></hp:p></s>'
    )
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Contents/section0.xml", xml)
    with pytest.raises(parse.ParseError, match="DOCTYPE") as e:
        await parse.parse_text(f)
    assert "SECRET-TEXT" not in e.value.reason


async def test_html_drops_scripts_and_styles_and_keeps_blocks(tmp_path):
    f = tmp_path / "a.htm"
    f.write_text(
        "<html><head><style>p{color:red}</style><script>var s = '<p>SECRET</p>';</script></head>"
        "<body><p>one &amp; two</p>three<br>four<ul><li>a</li><li>b</li></ul></body></html>",
        encoding="utf-8",
    )
    assert await parse.parse_text(f) == "one & two\nthree\nfour\na\nb\n"


async def test_utf16_text_with_a_bom_is_read(tmp_path):
    f = tmp_path / "export.csv"
    f.write_text(f"name,greeting\nclark,{KOREAN}", encoding="utf-16")  # Python writes the BOM
    assert await parse.parse_text(f) == f"name,greeting\nclark,{KOREAN}\n"


async def test_xml_is_text_not_parsed(tmp_path):
    f = tmp_path / "a.xml"
    xml = '<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "EXPANDED">]><s>&a;</s>'
    f.write_text(xml, encoding="utf-8")
    assert await parse.parse_text(f) == xml + "\n"  # the entity stays as written


async def test_hwpx_sections_in_number_order_and_a_table_cell_once(tmp_path):
    f = tmp_path / "a.hwpx"

    def section(body):
        return f'<s xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">{body}</s>'

    cell = "<hp:p><hp:run><hp:t>cell</hp:t></hp:run></hp:p>"
    with zipfile.ZipFile(f, "w") as z:
        for n in (0, 2, 10):
            z.writestr(f"Contents/section{n}.xml", section(f"<hp:p><hp:t>part {n}</hp:t></hp:p>"))
        z.writestr(
            "Contents/section1.xml",
            section(f"<hp:p><hp:run><hp:t>before</hp:t><hp:tbl>{cell}</hp:tbl><hp:t> after</hp:t></hp:run></hp:p>"),
        )
    lines = [line for line in (await parse.parse_text(f)).splitlines() if line]
    assert lines == ["part 0", "before after", "cell", "part 2", "part 10"]
