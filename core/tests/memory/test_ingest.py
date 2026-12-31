"""Folder ingestion against the real tables (marker db) with a fake parser: no child process, no model. Every test
removes its sources (with their documents) and its folder."""

import asyncio
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import ClassVar

import pytest
from postgrest.exceptions import APIError

from clark.common import files as common_files
from clark.documents.parse import ParseError
from clark.kernel.google import GoogleError
from clark.memory.worker import ingest, ingest_store

pytestmark = pytest.mark.db


class Parser:
    def __init__(self):
        self.calls: list[str] = []
        self.fail = False

    async def __call__(self, path: Path) -> str:
        self.calls.append(path.name)
        text = path.read_text(encoding="utf-8")
        if self.fail or "BAD" in text:
            raise ParseError("The file is damaged or not a valid .txt file (error).")
        return text


@pytest.fixture
async def made(db, tmp_path):
    sources: list[str] = []
    reports: list[str] = []

    async def source(folder: Path | None = None) -> dict:
        row = await db.insert("ingest_sources", {"kind": "local", "location": str(folder or tmp_path)})
        sources.append(row["id"])
        return row

    yield tmp_path, source, reports
    for sid in sources:
        await db.rpc("ingest_source_rm", p_id=sid)


@pytest.fixture
def parser(monkeypatch, made):
    _, _, reports = made

    async def report(db, body):
        reports.append(body)

    monkeypatch.setattr(ingest_store, "core_error", report)
    return Parser()


async def docs(db, tmp: Path) -> list[dict]:
    rows = await db.select("documents", columns="id,title,uri,writer", order="created_at")
    return [d for d in rows if (d["uri"] or "").startswith(tmp.as_uri())]


async def test_new_file_becomes_document(db, made, parser):
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    assert await ingest.Ingest(db, parser).scan(src)
    (doc,) = await docs(db, tmp)
    assert doc["uri"] == (tmp / "a.txt").as_uri() and doc["writer"] == "owner"
    (row,) = await db.select("ingest_files", source_id=src["id"])
    assert row["document_id"] == doc["id"] and row["problem"] is None and ":" in row["version"]


async def test_changed_file_replaces_document(db, made, parser):
    tmp, source, _ = made
    path = tmp / "a.txt"
    path.write_text("first " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    (before,) = await docs(db, tmp)
    path.write_text("second and longer " + uuid.uuid4().hex, encoding="utf-8")
    await ing.scan(src)
    (after,) = await docs(db, tmp)
    assert after["id"] == before["id"]
    assert (await db.select("documents", id=after["id"]))[0]["revision"] == 2
    chunks = await db.select("memories", columns="content", document_id=after["id"])
    assert chunks and chunks[0]["content"].startswith("second")
    assert (await db.select("ingest_files", source_id=src["id"]))[0]["document_id"] == after["id"]


async def test_removed_file_deletes_document(db, made, parser):
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    (tmp / "a.txt").unlink()
    await ing.scan(src)
    assert await docs(db, tmp) == []
    assert await db.select("ingest_files", source_id=src["id"]) == []


async def test_rename_keeps_document_identity_without_reparsing(db, made, parser):
    tmp, source, _ = made
    old, new = tmp / "old.txt", tmp / "new.txt"
    old.write_text("rename identity " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    (before,) = await docs(db, tmp)
    old.rename(new)
    await ing.scan(src)
    (after,) = await docs(db, tmp)
    assert after["id"] == before["id"] and after["uri"] == new.as_uri()
    assert parser.calls == ["old.txt"]


async def test_parse_error_recorded_reported_once_and_others_go_on(db, made, parser):
    tmp, source, reports = made
    (tmp / "bad.txt").write_text("BAD", encoding="utf-8")
    (tmp / "good.txt").write_text("fine " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    await ing.scan(src)
    assert [d["title"] for d in await docs(db, tmp)] == ["good"]
    rows = {Path(r["key"]).name: r for r in await db.select("ingest_files", source_id=src["id"])}
    assert rows["bad.txt"]["problem"].startswith("The file is damaged") and rows["good.txt"]["problem"] is None
    assert reports == [f"Ingestion could not read 1 file in {tmp}; Memory → Sources in the Clark app shows them."]


async def test_unsupported_formats_are_recorded_with_their_reason(
    db, made, parser
):  # parser: only its core_error patch
    tmp, source, reports = made
    (tmp / "old.hwp").write_bytes(b"x")
    (tmp / "pic.png").write_bytes(b"x")
    src = await source()
    await ingest.Ingest(db).scan(src)  # the real parser refuses both before it starts a child
    rows = {Path(r["key"]).name: r["problem"] for r in await db.select("ingest_files", source_id=src["id"])}
    assert rows["old.hwp"] == "Legacy .hwp files are not supported; save the document as .hwpx or .pdf."
    assert rows["pic.png"] == "No parser for .png files."
    assert len(reports) == 1 and "1 file " in reports[0]  # the picture is listed, not reported


async def test_unchanged_file_not_parsed_again(db, made, parser):
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    (tmp / "bad.txt").write_text("BAD", encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    await ing.scan(src)
    assert sorted(parser.calls) == ["a.txt", "bad.txt"]  # a file with a problem is not retried either


async def test_rescan_retries_problem_files(db, made, parser):
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    parser.fail = True
    await ing.scan(src)
    assert await docs(db, tmp) == []
    parser.fail = False
    assert await db.rpc("ingest_rescan", p_id=src["id"]) == 1
    await ing.scan(src)
    assert len(await docs(db, tmp)) == 1
    assert (await db.select("ingest_sources", id=src["id"]))[0]["cursor"].get("rescan")


async def test_junction_not_followed(db, made, parser):
    import _winapi

    tmp, source, _ = made
    outside = tmp.parent / f"outside-{uuid.uuid4().hex[:8]}"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside " + uuid.uuid4().hex, encoding="utf-8")
    folder = tmp / "watched"
    folder.mkdir()
    (folder / "in.txt").write_text("inside " + uuid.uuid4().hex, encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(folder / "link"))
    try:
        await ingest.Ingest(db, parser).scan(await source(folder))
        assert parser.calls == ["in.txt"]
    finally:
        os.rmdir(folder / "link")
        shutil.rmtree(outside)


async def test_missing_root_keeps_documents(db, made, parser):
    tmp, source, reports = made
    folder = tmp / "usb"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source(folder)
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    shutil.rmtree(folder)
    assert not await ing.scan(src) and not await ing.scan(src)
    assert len(await docs(db, tmp)) == 1 and len(await db.select("ingest_files", source_id=src["id"])) == 1
    assert (await db.select("ingest_sources", id=src["id"]))[0]["problem"]
    assert reports == [f"Ingestion cannot reach {folder}; its documents are kept."]
    folder.mkdir()
    (folder / "a.txt").write_text("alpha again", encoding="utf-8")
    assert await ing.scan(src)
    assert (await db.select("ingest_sources", id=src["id"]))[0]["problem"] is None


async def test_unreadable_subfolder_deletes_nothing_and_reports_once(db, made, parser, monkeypatch):
    from tests.trigger.test_files import unlistable

    tmp, source, reports = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    (tmp / "sub").mkdir()
    (tmp / "sub" / "b.txt").write_text("beta " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    parser.calls.clear()
    with monkeypatch.context() as m:
        unlistable(m, "sub")
        assert await ing.scan(src) and await ing.scan(src)
        assert len(await docs(db, tmp)) == 2 and len(await db.select("ingest_files", source_id=src["id"])) == 2
        assert parser.calls == []  # nothing parsed again
        problem = (await db.select("ingest_sources", id=src["id"]))[0]["problem"]
        assert problem == "1 path under the folder cannot be read (sub); its documents are kept."
        assert reports == [f"Ingestion cannot reach part of {tmp}; its documents are kept."]
    assert await ing.scan(src)
    assert (await db.select("ingest_sources", id=src["id"]))[0]["problem"] is None
    assert parser.calls == [] and len(await docs(db, tmp)) == 2


async def test_unstatable_file_deletes_nothing(db, made, parser, monkeypatch):
    from tests.trigger.test_files import unstatable

    tmp, source, reports = made
    (tmp / "locked.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    await ing.scan(src)
    (before,) = await db.select("ingest_files", source_id=src["id"])
    parser.calls.clear()
    with monkeypatch.context() as m:
        unstatable(m, "locked.txt")
        assert await ing.scan(src)
    (after,) = await db.select("ingest_files", source_id=src["id"])
    assert after == before and len(await docs(db, tmp)) == 1 and parser.calls == []
    assert reports == [f"Ingestion cannot reach part of {tmp}; its documents are kept."]


async def test_rescan_wakes(db, made, parser, monkeypatch):
    """The process reloads when `ingest_sources` changes: a rescan makes it read a problem file again."""
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    wakes: asyncio.Queue = asyncio.Queue()

    async def watch(db, table, flt):
        assert table == "ingest_sources"
        while True:
            yield await wakes.get()

    monkeypatch.setattr(ingest, "watch", watch)
    parser.fail = True
    src = await source()
    task = asyncio.create_task(ingest.Ingest(db, parser).run())
    try:
        await wakes.put(1)
        async with asyncio.timeout(15):
            while not await db.select("ingest_files", source_id=src["id"], not_null=("problem",)):
                await asyncio.sleep(0.05)
        parser.fail = False
        await db.rpc("ingest_rescan", p_id=src["id"])
        await wakes.put(1)
        async with asyncio.timeout(15):
            while not await docs(db, tmp):
                await asyncio.sleep(0.05)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_source_removed_during_scan_leaves_no_orphan(db, made, parser):
    tmp, source, _ = made
    (tmp / "a.txt").write_text("alpha " + uuid.uuid4().hex, encoding="utf-8")
    src = await source()

    async def parse_then_rm(path):
        parsed = await parser(path)
        await db.rpc("ingest_source_rm", p_id=src["id"])
        return parsed

    with pytest.raises(ingest_store.SourceGone):
        await ingest.Ingest(db, parse_then_rm).scan(src)
    assert await docs(db, tmp) == []


async def test_file_symlink_out_of_the_folder_not_read(db, made, parser, monkeypatch):
    """Creating a file symlink needs Developer Mode or elevation, so only where it leads is faked."""
    tmp, source, _ = made
    folder = tmp / "watched"
    folder.mkdir()
    (folder / "in.txt").write_text("inside " + uuid.uuid4().hex, encoding="utf-8")
    (folder / "link.txt").write_text("secret " + uuid.uuid4().hex, encoding="utf-8")
    real = common_files._resolve
    monkeypatch.setattr(
        common_files, "_resolve", lambda path: tmp / "outside.txt" if Path(path).name == "link.txt" else real(path)
    )
    await ingest.Ingest(db, parser).scan(await source(folder))
    assert parser.calls == ["in.txt"]


async def test_rm_running_during_scan_leaves_no_orphan(db, made, parser):
    """`ingest_source_rm` loops over many documents; a scan writing new files meanwhile must not outlive it."""
    tmp, source, _ = made
    for i in range(150):
        (tmp / f"f{i}.txt").write_text(f"alpha {i} " + uuid.uuid4().hex + (" word" * 2000), encoding="utf-8")
    src = await source()
    ing = ingest.Ingest(db, parser)
    assert await ing.scan(src)
    done = asyncio.Event()

    async def rm():
        try:
            await db.rpc("ingest_source_rm", p_id=src["id"])
        finally:
            done.set()

    async def keep_writing():
        n = 0
        while not done.is_set():
            path = tmp / f"new{n}.txt"
            path.write_text(f"beta {n} " + uuid.uuid4().hex, encoding="utf-8")
            n += 1
            try:
                await ing._read(path, "1:1", src["id"], None)
            except ingest_store.SourceGone:
                return

    async with asyncio.timeout(120):
        writer = asyncio.create_task(keep_writing())
        await asyncio.sleep(0.05)
        await asyncio.gather(rm(), writer)
    assert await docs(db, tmp) == []


# ---- Drive folders: a fake Drive and the real tables ----

FOLDER = "application/vnd.google-apps.folder"
GDOC = "application/vnd.google-apps.document"
ACCOUNT = "drive-test@example.com"


class FakeDrive:
    """Just enough of Drive v3 for the ingester: files.list, files.get, changes, export, download."""

    def __init__(self, tag: str, root: str):
        self.tag, self.root, self.files, self.log = tag, root, {}, []
        self.pending: list[dict] = []  # changes the next changes.list returns (in pages of `page`)
        self.page = 100
        self.add(root, FOLDER, parents=["mydrive"])

    def add(self, fid, mime="text/plain", parents=None, text="", name=None, trashed=False, mtime="1"):
        self.files[fid] = {
            "id": fid,
            "name": name or fid,
            "mimeType": mime,
            "modifiedTime": mtime,
            "size": str(len(text)),
            "parents": parents or [self.root],
            "webViewLink": f"https://drive.example/{self.tag}/{fid}",
            "trashed": trashed,
            "text": text,
        }
        return self.files[fid]

    def change(self, fid, **fields):
        """Edits a file (or removes it with remove=True) and queues the change."""
        if fields.pop("remove", False):
            self.files.pop(fid)
            self.pending.append({"fileId": fid, "removed": True})
            return
        self.files[fid].update(fields)
        self.pending.append({"fileId": fid, "removed": False, "file": self._meta(fid)})

    def _meta(self, fid):
        return {k: v for k, v in self.files[fid].items() if k != "text"}

    async def call(self, method, url, *, params=None, **_):
        self.log.append((url.rsplit("/", 1)[-1], dict(params or {})))
        if url.endswith("/changes/startPageToken"):
            return {"startPageToken": "t0"}
        fid = url.rsplit("/", 1)[-1]
        if fid not in self.files:
            raise GoogleError("notFound", 404)
        return self._meta(fid)

    async def pages(self, url, params):
        self.log.append((url.rsplit("/", 1)[-1], dict(params)))
        assert params["supportsAllDrives"] == "true" and params["includeItemsFromAllDrives"] == "true"
        if url.endswith("/changes"):
            assert params["includeRemoved"] == "true" and params["pageToken"]
            rows, self.pending = self.pending, []
            chunks = [rows[i : i + self.page] for i in range(0, len(rows), self.page)] or [[]]
            for i, part in enumerate(chunks):
                last = i == len(chunks) - 1
                yield {
                    "changes": part,
                    **({"newStartPageToken": f"t{len(self.log)}"} if last else {"nextPageToken": f"p{i}"}),
                }
            return
        parent = params["q"].split("'")[1]
        if parent not in self.files or self.files[parent]["trashed"]:
            yield {"files": []}  # a trashed or unreadable folder lists nothing
            return
        yield {
            "files": [
                self._meta(f)
                for f in self.files
                if self.files[f]["parents"] == [parent] and not self.files[f]["trashed"]
            ]
        }

    async def fetch(self, method, url, *, params=None, **_):
        fid = url.split("/files/")[1].split("/")[0]
        self.log.append(("export" if url.endswith("/export") else "get", dict(params or {})))

        class Response:
            content = self.files[fid]["text"].encode()

        return Response

    async def download(self, url, dest, *, params=None):
        self.log.append(("download", dict(params or {})))
        dest.write_text(self.files[url.rsplit("/", 1)[-1]]["text"], encoding="utf-8")


@pytest.fixture
async def drive(db, made, parser):
    tag, root = uuid.uuid4().hex[:8], f"root-{uuid.uuid4().hex[:8]}"
    fake = FakeDrive(tag, root)
    row = await db.insert("ingest_sources", {"kind": "drive", "location": root, "account": ACCOUNT})
    yield fake, row
    await db.rpc("ingest_source_rm", p_id=row["id"])


def drive_ingest(db, parser, fake):
    return ingest.Ingest(db, parser, api_for=lambda account: fake).drive


async def drive_docs(db, fake) -> dict[str, dict]:
    rows = await db.select("documents", columns="id,title,uri,writer")
    return {
        d["uri"].rsplit("/", 1)[-1]: d
        for d in rows
        if (d["uri"] or "").startswith(f"https://drive.example/{fake.tag}/")
    }


async def cursor(db, row) -> dict:
    return (await db.select("ingest_sources", id=row["id"]))[0]["cursor"]


async def test_first_run_lists_and_stores_token(db, drive, parser):
    fake, row = drive
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    assert await ing.scan(row)
    (doc,) = (await drive_docs(db, fake)).values()
    assert doc["uri"] == f"https://drive.example/{fake.tag}/a" and doc["writer"] == "owner"
    assert (await cursor(db, row))["page_token"] == "t0"
    assert datetime.fromisoformat((await cursor(db, row))["checked_at"])
    (file,) = await db.select("ingest_files", source_id=row["id"])
    assert file["key"] == "a" and file["document_id"] == doc["id"] and file["problem"] is None


async def test_change_inside_folder_ingested(db, drive, parser):
    fake, row = drive
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    fake.change("a")
    assert await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"a"}
    fake.change("a", text="second " + uuid.uuid4().hex, modifiedTime="2")
    await ing.scan(row)
    (doc,) = (await drive_docs(db, fake)).values()
    assert (await db.select("memories", columns="content", document_id=doc["id"]))[0]["content"].startswith("second")


async def test_change_outside_folder_ignored(db, drive, parser):
    fake, row = drive
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    fake.add("elsewhere", parents=["mydrive"], text="outside " + uuid.uuid4().hex)
    fake.change("elsewhere")
    await ing.scan(row)
    assert await drive_docs(db, fake) == {} and parser.calls == []


async def test_subfolder_file_ingested(db, drive, parser):
    fake, row = drive
    fake.add("sub", FOLDER)
    fake.add("deep", FOLDER, parents=["sub"])
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)  # the listing fills the folder cache
    fake.add("new", parents=["deep"], text="deep " + uuid.uuid4().hex)
    fake.change("new")
    await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"new"}


async def test_unknown_parent_is_fetched_once(db, drive, parser):
    fake, row = drive
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    fake.add("late", FOLDER)  # a folder made after the listing: not in the cache
    fake.add("f1", parents=["late"], text="one " + uuid.uuid4().hex)
    fake.add("f2", parents=["late"], text="two " + uuid.uuid4().hex)
    fake.change("f1")
    fake.change("f2")
    await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"f1", "f2"}
    assert [k for k, p in fake.log if k == "late"] == ["late"]


async def test_moved_out_deletes_document(db, drive, parser):
    fake, row = drive
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    fake.add("b", text="beta " + uuid.uuid4().hex)
    fake.add("c", text="gamma " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"a", "b", "c"}
    fake.change("a", parents=["mydrive"])  # moved out
    fake.change("b", trashed=True)
    fake.change("c", remove=True)
    await ing.scan(row)
    assert await drive_docs(db, fake) == {}
    assert await db.select("ingest_files", source_id=row["id"]) == []


async def test_new_start_token_stored_after_last_page(db, drive, parser):
    fake, row = drive
    fake.page = 2
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    for n in range(5):
        fake.add(f"f{n}", text=f"n{n} " + uuid.uuid4().hex)
        fake.change(f"f{n}")
    await ing.scan(row)
    assert len(await drive_docs(db, fake)) == 5
    token = (await cursor(db, row))["page_token"]
    assert token.startswith("t") and token != "t0"


async def test_native_doc_exported(db, drive, parser):
    fake, row = drive
    fake.add("g", GDOC, text="# native " + uuid.uuid4().hex, name="Plan")
    await drive_ingest(db, parser, fake).scan(row)
    (doc,) = (await drive_docs(db, fake)).values()
    assert doc["title"] == "Plan"
    assert any(
        k == "export" and p["mimeType"] == "text/markdown" and p["supportsAllDrives"] == "true" for k, p in fake.log
    )
    assert parser.calls == []  # exported text goes straight in, no parser child


async def test_drive_failure_keeps_documents_and_reports_once(db, drive, parser, made):
    fake, row = drive
    reports = made[2]
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)

    async def broken(*a, **k):
        raise GoogleError("authError", 401)
        yield  # pragma: no cover

    fake.pages = broken
    assert not await ing.scan(row) and not await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"a"} and len(reports) == 1


async def test_drive_missing_root_keeps_documents(db, drive, parser, made):
    fake, row = drive
    reports = made[2]
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    root = fake.files[fake.root]
    root["trashed"] = True  # the owner trashed the folder: a full listing would come back empty
    assert not await ing.scan(row, full=True) and not await ing.scan(row, full=True)
    fake.pending = []
    fake.change(fake.root)  # and the changes path reaches the same relist
    assert not await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"a"} and len(reports) == 1
    assert (await db.select("ingest_sources", id=row["id"]))[0]["problem"]
    root["trashed"] = False
    assert await ing.scan(row, full=True)
    assert (await db.select("ingest_sources", id=row["id"]))[0]["problem"] is None
    del fake.files[fake.root]  # lost access: 404
    assert not await ing.scan(row, full=True)
    assert set(await drive_docs(db, fake)) == {"a"}


async def test_drive_os_error_is_a_stored_problem(db, drive, parser):
    fake, row = drive
    fake.add("a", text="alpha " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)

    async def disk_full(path):
        raise OSError("disk")

    ing.parse = disk_full
    fake.add("b", text="beta " + uuid.uuid4().hex)
    fake.change("b")
    assert await ing.scan(row)
    rows = {r["key"]: r for r in await db.select("ingest_files", source_id=row["id"])}
    assert rows["b"]["problem"] == "The file could not be saved for reading."
    assert (await cursor(db, row))["page_token"] != "t0"


async def test_folder_moved_out_deletes_its_documents(db, drive, parser):
    fake, row = drive
    fake.add("sub", FOLDER)
    fake.add("in-sub", parents=["sub"], text="inside " + uuid.uuid4().hex)
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"in-sub"}
    fake.change("sub", parents=["mydrive"])
    await ing.scan(row)
    assert await drive_docs(db, fake) == {}


async def test_expired_token_falls_back_to_a_relist(db, drive, parser):
    fake, row = drive
    ing = drive_ingest(db, parser, fake)
    await ing.scan(row)
    fake.add("late", text="late " + uuid.uuid4().hex)  # no change was queued for it
    original = fake.pages

    async def expired(url, params):
        if url.endswith("/changes"):
            raise GoogleError("invalid", 410)
        async for page in original(url, params):
            yield page

    fake.pages = expired
    assert await ing.scan(row)
    assert set(await drive_docs(db, fake)) == {"late"}


async def test_a_file_the_database_refuses_does_not_stop_the_next():
    class RefusingDb:
        stored: ClassVar[list[str]] = []

        async def rpc(self, name, p):
            if p["key"] == "bad":
                raise APIError({"message": "value too long", "code": "22001"})
            self.stored.append(p["key"])

    async def load():
        return "Title", "some text", "https://drive.google.com/x"  # not file: no stat of the key

    files = ingest_store.Files(RefusingDb())
    assert await files.store("bad", "1:1", "s", None, load) == ingest_store.NOT_STORED
    assert await files.store("good", "1:1", "s", None, load) is None
    assert RefusingDb.stored == ["good"]
    assert files.refused == {"s"}  # a Drive source is listed in full at its next pass: its token moved past the file
