import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from clark.kernel.db import storable
from clark.trigger import files

db_test = pytest.mark.db


def put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_scan_and_apply_pure(tmp_path):
    put(tmp_path / "a.txt")
    put(tmp_path / "sub" / "b.txt", "bb")
    put(tmp_path / "sub" / "c.log")
    put(tmp_path / "sub" / "deep" / "d.txt")
    seen = files.scan(tmp_path, "*.txt", [str(tmp_path)], [])
    assert sorted(seen) == ["a.txt", "sub/b.txt", "sub/deep/d.txt"]
    assert seen["sub/b.txt"][1] == 2
    assert files.scan(tmp_path, "sub/*.txt", [str(tmp_path)], []) == {
        "sub/b.txt": seen["sub/b.txt"],
        "sub/deep/d.txt": seen["sub/deep/d.txt"],
    }

    put(tmp_path / "new.txt")
    (tmp_path / "a.txt").write_text("longer")
    (tmp_path / "sub" / "b.txt").unlink()
    new, changes = files.apply(tmp_path, "*.txt", seen, {"new.txt", "a.txt", "sub/b.txt", "sub/c.log"}, [str(tmp_path)])
    assert changes == [("a.txt", "changed"), ("new.txt", "created"), ("sub/b.txt", "removed")]
    assert sorted(new) == ["a.txt", "new.txt", "sub/deep/d.txt"]

    import shutil

    shutil.rmtree(tmp_path / "sub")  # Windows reports the folder, not the files in it
    new, changes = files.apply(tmp_path, "*.txt", new, {"sub"}, [str(tmp_path)])
    assert changes == [("sub/deep/d.txt", "removed")]
    put(tmp_path / "sub" / "x.txt")  # a folder that appears whole
    _, changes = files.apply(tmp_path, "*.txt", new, {"sub"}, [str(tmp_path)])
    assert changes == [("sub/x.txt", "created")]
    with pytest.raises(OSError):
        files.apply(tmp_path / "gone", "*", {}, {""}, [str(tmp_path)])


def test_a_name_postgres_cannot_store_is_never_taken_for_removed(tmp_path):
    put(tmp_path / "a\ud800.txt")
    roots, unreadable = [str(tmp_path)], []
    seen = files.scan(tmp_path, "*", roots, unreadable)
    assert storable(seen) == seen  # the cursor comes back as it was stored
    stored = files.scan(tmp_path, "*", roots, [])
    assert files._diff(seen, stored) == []
    (tmp_path / "a\ud800.txt").write_text("longer")
    assert [c for _, c in files._diff(storable(seen), files.scan(tmp_path, "*", roots, []))] == ["changed"]
    (tmp_path / "a\ud800.txt").unlink()
    assert [c for _, c in files._diff(storable(seen), files.scan(tmp_path, "*", roots, []))] == ["removed"]


@asynccontextmanager
async def watched(db, folder, *, cursor=None, start=True):
    """An Agent allowed `folder`, a file_watch trigger on it, and (when `start`) the watching loop. Yields the row."""
    tag = uuid.uuid4().hex[:8]
    agent = await db.insert(
        "agents", {"slug": f"t-fw-{tag}", "name": "f", "enabled": False, "permissions": {"paths": [str(folder.parent)]}}
    )
    row = await db.insert(
        "triggers",
        {
            "agent_id": agent["id"],
            "kind": "file_watch",
            "spec": {"folder": str(folder), "glob": "*"},
            "cursor": cursor or {},
        },
    )
    loop = asyncio.create_task(files.watching(db)) if start else None
    try:
        yield row
    finally:
        if loop:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
        await db.delete("agents", id=agent["id"])


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not (found := await check()):
            await asyncio.sleep(0.1)
    return found


async def events_of(db, row):
    return await db.select("events", trigger_id=row["id"], order="created_at")


async def cursor_seen(db, row):
    return (await db.select("triggers", id=row["id"]))[0]["cursor"].get("seen")


def counted(monkeypatch, name):
    """`await more(n)`: `files.<name>` was called `n` more times."""
    calls, real = [], getattr(files, name)

    def wrapped(*args):
        calls.append(args)
        return real(*args)

    async def more(n: int) -> None:
        target = len(calls) + n
        await until(lambda: asyncio.sleep(0, len(calls) >= target))

    monkeypatch.setattr(files, name, wrapped)
    return more


async def paths_after(db, row, folder, n: int) -> list[str]:
    """The paths of the events once a file created now, `last.txt`, brought the `n`th: what came before it is in."""
    put(folder / "last.txt")
    await until(lambda: _count(db, row, n))
    return [e["payload"]["path"] for e in await events_of(db, row)]


@db_test
async def test_first_start_is_baseline(db, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0.3)
    folder = tmp_path / "w"
    put(folder / "old.txt")
    async with watched(db, folder) as row:
        seen = await until(lambda: cursor_seen(db, row))
        assert list(seen) == ["old.txt"]
        assert await paths_after(db, row, folder, 1) == ["last.txt"]


@db_test
async def test_changes_while_off_found_at_start(db, tmp_path):
    folder = tmp_path / "w"
    put(folder / "keep.txt")
    put(folder / "edit.txt")
    put(folder / "gone.txt")
    cursor = {"seen": files.scan(folder, "*", [str(folder)], [])}
    put(folder / "new.txt")
    (folder / "edit.txt").write_text("changed text")
    (folder / "gone.txt").unlink()
    async with watched(db, folder, cursor=cursor) as row:
        got = await until(lambda: _count(db, row, 3))
        assert sorted((e["payload"]["path"], e["payload"]["change"]) for e in got) == [
            ("edit.txt", "changed"),
            ("gone.txt", "removed"),
            ("new.txt", "created"),
        ]
        assert all(e["source"] == "file_watch" for e in got)
        assert {e["body"] for e in got} >= {f"File created: {folder / 'new.txt'}"}


async def _count(db, row, n):
    got = await events_of(db, row)
    return got if len(got) >= n else None


@db_test
async def test_writes_settle_into_one_event(db, tmp_path, monkeypatch):
    now, told, real = 0.0, [], files.awatch

    async def awatch(*args, **kwargs):
        async for changed in real(*args, **kwargs):
            told.append(bool(changed))
            yield changed

    monkeypatch.setattr(files, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(files, "awatch", awatch)
    folder = tmp_path / "w"
    folder.mkdir()
    async with watched(db, folder) as row:
        await until(lambda: _seen_is_set(db, row))
        await until(lambda: asyncio.sleep(0, bool(told)))  # it watches
        for i in range(5):
            told.clear()
            (folder / "big.bin").write_text("x" * (i + 1))
            await until(lambda: asyncio.sleep(0, any(told)))
            now += files.FILE_WATCH_SETTLE_SECONDS / 2  # never quiet for the whole time
        # a round without news: Windows may tell of one write twice
        await until(lambda: asyncio.sleep(0, told[-2:] == [False, False]))
        assert await events_of(db, row) == []
        now += files.FILE_WATCH_SETTLE_SECONDS
        got = await until(lambda: _count(db, row, 1))
        assert [(e["payload"]["path"], e["payload"]["change"]) for e in got] == [("big.bin", "created")]
        assert got[0]["payload"]["size"] == 5


async def _seen_is_set(db, row):
    return await cursor_seen(db, row) is not None


@db_test
async def test_cursor_write_does_not_restart(db, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0.3)
    starts = []
    real = files._follow

    async def counting(db_, row):
        starts.append(row["id"])
        return await real(db_, row)

    monkeypatch.setattr(files, "_follow", counting)
    fitted, reconcile = [], files.events.reconcile

    async def fitting(*args):
        await reconcile(*args)
        fitted.append(1)

    monkeypatch.setattr(files.events, "reconcile", fitting)
    folder = tmp_path / "w"
    folder.mkdir()
    async with watched(db, folder) as row:
        await until(lambda: _seen_is_set(db, row))
        put(folder / "a.txt")
        await until(lambda: cursor_seen(db, row))  # the batch stored its cursor: an UPDATE on the row
        before = len(fitted)
        await db.update("triggers", {"problem": None}, id=row["id"])  # one more: the row was read since the store
        await until(lambda: asyncio.sleep(0, len(fitted) > before))
        assert starts == [row["id"]]


@db_test
async def test_missing_folder_reports_once_no_removed(db, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0.3)
    scans = counted(monkeypatch, "scan")
    monkeypatch.setattr(files, "RETRY_SECONDS", 0.3)
    folder = tmp_path / "w"
    put(folder / "a.txt")
    away = tmp_path / "away"
    async with watched(db, folder) as row:
        await until(lambda: _seen_is_set(db, row))
        folder.rename(away)
        async with asyncio.timeout(15):
            await until(lambda: _problem(db, row))
            await scans(3)  # several retries: still one problem
            notes = list(await db.select("messages", kind="error", from_agent=row["agent_id"]))
            assert len(notes) == 1 and "cannot be read" in notes[0]["body"]
            assert await events_of(db, row) == []
            away.rename(folder)
            await until(lambda: _cleared(db, row))
        assert await paths_after(db, row, folder, 1) == ["last.txt"]


async def _problem(db, row):
    return (await db.select("triggers", id=row["id"]))[0]["problem"]


async def _cleared(db, row):
    return (await db.select("triggers", id=row["id"]))[0]["problem"] is None


@db_test
async def test_folder_lost_after_removals_does_not_repeat_them(db, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0.3)
    monkeypatch.setattr(files, "RETRY_SECONDS", 0.3)
    folder = tmp_path / "w"
    put(folder / "a.txt")
    put(folder / "b.txt")
    away = tmp_path / "away"
    async with watched(db, folder) as row:
        await until(lambda: _seen_is_set(db, row))
        (folder / "a.txt").unlink()
        (folder / "b.txt").unlink()
        await until(lambda: _count(db, row, 2))
        folder.rename(away)
        await until(lambda: _problem(db, row))
        away.rename(folder)
        await until(lambda: _cleared(db, row))
        assert await paths_after(db, row, folder, 3) == ["a.txt", "b.txt", "last.txt"]


@db_test
async def test_revoked_permission_keeps_changes_for_later(db, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0.3)
    monkeypatch.setattr(files, "RETRY_SECONDS", 0.3)
    roots = counted(monkeypatch, "_roots")
    folder = tmp_path / "w"
    folder.mkdir()
    async with watched(db, folder) as row:
        await until(lambda: _seen_is_set(db, row))
        agent = (await db.select("agents", id=row["agent_id"]))[0]
        await db.update("agents", {"permissions": {"paths": []}}, id=agent["id"])
        put(folder / "late.txt")
        await roots(2)  # refused when the change had settled, and at the retry after it
        assert await events_of(db, row) == []
        assert await cursor_seen(db, row) == {}
        await db.update("agents", {"permissions": agent["permissions"]}, id=agent["id"])
        got = await until(lambda: _count(db, row, 1))
        assert [e["payload"]["path"] for e in got] == ["late.txt"]


async def test_a_change_between_the_scan_and_the_watch_is_told(tmp_path, monkeypatch):
    """The scan is stored before Windows is asked to tell of changes: what came between the two was lost until the
    next change of the same file, or the next start. No database."""
    monkeypatch.setattr(files, "FILE_WATCH_SETTLE_SECONDS", 0)
    real, told = files.awatch, []

    async def awatch(*args, **kwargs):
        put(tmp_path / "between.txt")
        async for changed in real(*args, **kwargs):
            yield changed

    async def commit(db, row, folder, new, changes):
        told.extend(changes)
        return not changes

    async def roots(db, row):
        return [str(tmp_path)]

    monkeypatch.setattr(files, "awatch", awatch)
    monkeypatch.setattr(files, "_commit", commit)
    monkeypatch.setattr(files, "_roots", roots)
    async with asyncio.timeout(5):
        await files._watch_folder(None, {}, tmp_path, "*", {})
    assert told == [("between.txt", "created")]


def unlistable(monkeypatch, name):
    """`os.walk` as if the folder `name` could not be listed (an ACL change, an offline share)."""
    real = os.walk

    def walk(top, onerror=None, **kw):
        for dirpath, dirs, names in real(top, **kw):
            if os.path.basename(dirpath) == name:
                dirs[:] = []
                onerror(PermissionError(13, "Access is denied", dirpath))
                continue
            yield dirpath, dirs, names

    monkeypatch.setattr(files.os, "walk", walk)


def unstatable(monkeypatch, name):
    real = files.Path.stat

    def stat(self, **kw):
        if self.name == name:
            raise PermissionError(13, "Access is denied", str(self))
        return real(self, **kw)

    monkeypatch.setattr(files.Path, "stat", stat)


def test_unlistable_subfolder_is_recorded_not_dropped(tmp_path, monkeypatch):
    put(tmp_path / "a.txt")
    put(tmp_path / "sub" / "b.txt")
    put(tmp_path / "sub" / "deep" / "c.txt")
    seen = files.scan(tmp_path, "*", [str(tmp_path)], [])
    unlistable(monkeypatch, "sub")
    unreadable: list[str] = []
    assert sorted(files.scan(tmp_path, "*", [str(tmp_path)], unreadable)) == ["a.txt"]
    assert unreadable == ["sub"]
    new = {}
    files.keep_unread(new, seen, unreadable)
    assert new == {k: seen[k] for k in ("sub/b.txt", "sub/deep/c.txt")}
    # the watcher keeps what it cannot see: no "removed"
    _, changes = files.apply(tmp_path, "*", seen, {"sub"}, [str(tmp_path)])
    assert changes == []


def test_unstatable_file_is_recorded_not_dropped(tmp_path, monkeypatch):
    put(tmp_path / "a.txt")
    put(tmp_path / "locked.txt")
    seen = files.scan(tmp_path, "*", [str(tmp_path)], [])
    unstatable(monkeypatch, "locked.txt")
    unreadable: list[str] = []
    assert sorted(files.scan(tmp_path, "*", [str(tmp_path)], unreadable)) == ["a.txt"]
    assert unreadable == ["locked.txt"]
    assert files.apply(tmp_path, "*", seen, {""}, [str(tmp_path)])[1] == []
    assert files.apply(tmp_path, "*", seen, {"locked.txt"}, [str(tmp_path)])[1] == []


def test_walk_refuses_what_resolves_outside_the_roots(tmp_path):
    import _winapi

    inner = tmp_path / "allowed" / "w"
    put(inner / "ok.txt")
    put(tmp_path / "outside" / "secret.txt")
    _winapi.CreateJunction(str(tmp_path / "outside"), str(inner / "jn"))
    roots = [str(tmp_path / "allowed")]
    assert sorted(files.scan(inner, "*", roots, [])) == ["ok.txt"]
    new, _ = files.apply(inner, "*", {}, {"jn"}, roots)  # a touched junction must not be walked
    assert new == {}
    _winapi.CreateJunction(str(tmp_path / "outside"), str(tmp_path / "allowed" / "jbase"))
    with pytest.raises(files.PathRefused):  # a watched base that is itself a junction leading out
        files.scan(tmp_path / "allowed" / "jbase", "*", roots, [])


async def test_dedup_keys_use_a_generation_not_the_mtime(monkeypatch):
    sent = []

    async def permitted(db, row):
        return True

    async def emit(db, row, *, dedup, **_):
        sent.append(dedup)

    async def store(db, row, **changes):
        row["cursor"] = {**row["cursor"], **changes}
        return True

    monkeypatch.setattr(files.events, "folder_permitted", permitted)
    monkeypatch.setattr(files.events, "emit", emit)
    monkeypatch.setattr(files.events, "store_cursor", store)
    row = {"cursor": {}, "spec": {}}
    folder = files.Path("w")
    once = {"a": [0, 1]}  # mtime 0 must not raise nor be treated as missing
    await files._commit(None, row, folder, once, [("a", "created")])
    await files._commit(None, row, folder, {}, [("a", "removed")])
    again = sent[1]
    row["cursor"] = {"seen": once, "gen": {"a": 1}}  # the removal's cursor was never stored: delivered again
    await files._commit(None, row, folder, {}, [("a", "removed")])
    assert sent[2] == again
    await files._commit(None, row, folder, once, [("a", "created")])  # stored; restored with the same mtime
    await files._commit(None, row, folder, {}, [("a", "removed")])  # a genuine repeat removal
    assert sent[-1] != again and len(set(sent)) == len(sent) - 1
