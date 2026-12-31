"""The file_watch trigger: one task per enabled row follows its folder with watchfiles (the OS's change notifications,
so a quiet folder costs nothing) and emits one event per file that has been quiet for FILE_WATCH_SETTLE_SECONDS."""

import asyncio
import contextlib
import fnmatch
import logging
import os
import time
from pathlib import Path

from watchfiles import awatch

from clark.common.files import PathRefused, inside
from clark.kernel.db import storable
from clark.kernel.live import watch
from clark.kernel.permissions import allowed_paths
from clark.trigger import events

log = logging.getLogger("clark.trigger.files")

FILE_WATCH_SETTLE_SECONDS = 2  # a path must be quiet this long before it is read: a copy in progress is one event
RETRY_SECONDS = 30  # an unreadable folder is read again this often
PROBLEM = "The watched folder "
TICK_MS = 250  # how often the watcher returns control while quiet (to settle paths and notice a lost folder)


def matches(rel: str, glob: str) -> bool:
    """Whether a path under the folder fits spec.glob: one pattern, or several with `|` between them, which no Windows
    file name can hold."""
    return any(fnmatch.fnmatch(rel, one.strip()) for one in glob.split("|"))


def _stat(folder: Path, full: Path, found: dict[str, list[int]], unreadable: list[str]) -> None:
    """One file into `found`; a file gone since the listing is absent, one that cannot be read is `unreadable`."""
    rel = storable(full.relative_to(folder).as_posix())  # as the cursor holds it, or it would read as removed
    try:
        st = full.stat()
    except FileNotFoundError:
        return
    except OSError:
        unreadable.append(rel)  # present, version unknown: never taken for removed
        return
    found[rel] = [st.st_mtime_ns, st.st_size]


def _walk(folder: Path, base: Path, glob: str, roots: list[str], unreadable: list[str]) -> dict[str, list[int]]:
    """The matching files under `base`. The base and every file must resolve inside `roots` (a link or junction must
    not lead out of permissions.paths); a base that does not is skipped, so `scan` checks the folder.
    A folder that cannot be listed and a file that cannot be stat'ed go to `unreadable` (paths under `folder`)."""
    found: dict[str, list[int]] = {}
    try:
        inside(str(base), roots)
    except PathRefused:
        return found

    def lost(e: OSError) -> None:
        unreadable.append(storable(Path(e.filename or base).relative_to(folder).as_posix()))

    for dirpath, dirs, names in os.walk(base, onerror=lost):
        dirs[:] = [d for d in dirs if not os.path.isjunction(Path(dirpath, d))]  # a junction may lead out of the folder
        for name in names:
            full = Path(dirpath, name)
            if not matches(full.relative_to(folder).as_posix(), glob):
                continue
            try:
                inside(str(full), roots)
            except PathRefused:
                continue
            _stat(folder, full, found, unreadable)
    return found


def under(rel: str, paths: list[str]) -> bool:
    """Whether `rel` is one of `paths` or lies under one ("." is the whole folder)."""
    return any(p in ("", ".") or rel == p or rel.startswith(f"{p}/") for p in paths)


def keep_unread(new: dict, seen: dict, unreadable: list[str]) -> None:
    """Puts the entries of `seen` under `unreadable` into `new` as they were: what cannot be read is not removed."""
    if unreadable:
        log.warning("%d path(s) under a watched folder cannot be read; they are kept as they were", len(unreadable))
        new.update({k: v for k, v in seen.items() if under(k, unreadable)})


def scan(folder: Path, glob: str, roots: list[str], unreadable: list[str]) -> dict[str, list[int]]:
    """The files under `folder`, recursive, whose path under it (with `/`) matches `glob`: `[mtime_ns, size]` each.
    Raises OSError when the folder cannot be read. A subfolder or file that cannot be read is not in the result but
    in `unreadable` (paths under the folder): the caller must not take it for removed."""
    inside(str(folder), roots)  # PathRefused: the folder itself leads out
    os.listdir(folder)
    return _walk(folder, folder, glob, roots, unreadable)


def apply(
    folder: Path, glob: str, seen: dict, touched: set[str], roots: list[str]
) -> tuple[dict, list[tuple[str, str]]]:
    """Re-reads only the touched relative paths ("" is the whole folder) and returns the new `seen` and the sorted
    changes. A touched folder means its subtree, which covers a deleted folder Windows reports as one path."""
    if not folder.is_dir():
        raise FileNotFoundError(f"{folder} is not a readable folder")
    new = dict(seen)
    unreadable: list[str] = []
    for rel in touched:
        prefix = f"{rel}/" if rel else ""
        for key in [k for k in new if k == rel or k.startswith(prefix)]:
            del new[key]
        target = folder / rel if rel else folder
        try:
            is_dir = target.is_dir()
        except OSError:  # a denied stat raises here (only "not found" kinds read as False)
            unreadable.append(rel)
            continue
        if is_dir:
            new.update(_walk(folder, target, glob, roots, unreadable))
        elif matches(rel, glob):
            with contextlib.suppress(PathRefused):
                inside(str(target), roots)
                _stat(folder, target, new, unreadable)
    keep_unread(new, seen, unreadable)
    return new, _diff(seen, new)


def _diff(seen: dict, new: dict) -> list[tuple[str, str]]:
    changes = [(k, "removed") for k in seen if k not in new]
    changes += [(k, "created" if k not in seen else "changed") for k, v in new.items() if seen.get(k) != v]
    return sorted(changes)


class _Denied(Exception):
    """The Agent no longer holds the folder: nothing is emitted or stored, so the changes come again later."""


async def _commit(db, row: dict, folder: Path, new: dict, changes: list[tuple[str, str]]) -> bool:
    """Emits the changes, then stores `seen` and the generations once (compare-and-set). False when the cursor was
    reset meanwhile (D-AR); `_Denied` when the folder is no longer permitted. No event cap (D-Z).
    A change's dedup key holds the path's generation in the cursor: the same on a re-delivery (the cursor was not
    stored yet), new after each stored change, so a real repeat (restored, removed again) is not swallowed.
    ponytail: `seen` and `gen` hold one entry per file in the cursor jsonb; millions of files need a hash store."""
    if changes and not await events.folder_permitted(db, row):
        raise _Denied
    gen = dict(row["cursor"].get("gen", {}))
    on = row["spec"].get("on")  # the changes that fire; absent: all
    for path, change in changes:
        if on and change not in on:
            continue
        mtime, size = new.get(path, (None, None))
        await events.emit(
            db,
            row,
            dedup=f"{path}:{change}:{gen.get(path, 0) + 1}",
            body=f"File {change}: {folder / path}",
            payload={"folder": str(folder), "path": path, "change": change, "size": size, "mtime_ns": mtime},
        )
    for path, _ in changes:
        gen[path] = gen.get(path, 0) + 1
    return await events.store_cursor(db, row, seen=new, gen=gen)


async def _roots(db, row: dict) -> list[str]:
    agents = await db.select("agents", id=row["agent_id"])
    if not agents:
        raise _Denied
    roots = allowed_paths(agents[0])
    try:
        inside(row["spec"]["folder"], roots)
    except PathRefused:
        raise _Denied from None  # read nothing: what changes meanwhile is found when the permission is back
    return roots


async def _follow(db, row: dict) -> None:
    """Follows one row until its cursor is reset (re-enabled) or its task is cancelled."""
    folder, glob = Path(row["spec"]["folder"]), row["spec"]["glob"]
    seen = row["cursor"].get("seen")
    while True:
        try:
            unreadable: list[str] = []
            new = await asyncio.to_thread(scan, folder, glob, await _roots(db, row), unreadable)
            if seen is not None:
                keep_unread(new, seen, unreadable)
            changes = [] if seen is None else _diff(seen, new)  # first start: a baseline, no events (D-AR)
            await events.clear(db, [row], PROBLEM)
            if not await _commit(db, row, folder, new, changes):
                return
            seen = new
            await _watch_folder(db, row, folder, glob, seen)
            return
        except (_Denied, PathRefused):
            await asyncio.sleep(RETRY_SECONDS)
            seen = row["cursor"].get("seen")  # what was stored, not what this loop only read
        except OSError as e:
            await events.report(
                db,
                [row],
                PROBLEM,
                f"{PROBLEM}{folder} cannot be read ({type(e).__name__}); it is checked again every {RETRY_SECONDS} s.",
                events.PERMISSION_PROBLEM,
                same=PROBLEM,
            )
            await asyncio.sleep(RETRY_SECONDS)
            seen = row["cursor"].get("seen")


async def _watch_folder(db, row: dict, folder: Path, glob: str, seen: dict) -> None:
    """Returns when the cursor was reset; raises OSError when the folder is lost. A file written without a pause
    never settles and is reported when the writing stops."""
    pending: dict[str, float] = {}
    first = True
    async for changed in awatch(
        folder, watch_filter=None, debounce=200, rust_timeout=TICK_MS, yield_on_timeout=True, recursive=True
    ):
        if not await asyncio.to_thread(folder.is_dir):
            raise FileNotFoundError(f"{folder} is gone")
        now = time.monotonic()
        for _, path in changed:
            rel = os.path.relpath(path, folder).replace("\\", "/")
            if not rel.startswith(".."):
                pending[rel if rel != "." else ""] = now
        if first:  # what changed after the scan `seen` comes from and before the watch began: nobody tells of it
            first = False
            _, missed = await asyncio.to_thread(apply, folder, glob, seen, {""}, await _roots(db, row))
            pending |= {path: now for path, _ in missed}
        ready = {p for p, t in pending.items() if now - t >= FILE_WATCH_SETTLE_SECONDS}
        if not ready:
            continue
        new, changes = await asyncio.to_thread(apply, folder, glob, seen, ready, await _roots(db, row))
        for p in ready:
            del pending[p]
        if not await _commit(db, row, folder, new, changes):
            return
        seen = new


async def _task(db, trigger_id: str) -> None:
    while rows := await db.select("triggers", id=trigger_id, enabled=True):
        await _follow(db, rows[0])  # returns after a reset by enabling again: start over from the new cursor


async def watching(db) -> None:
    """One task per enabled file_watch row. A task is restarted only when its row's spec changes (its own cursor
    writes and the 30 s safety read must not); a row that appears or goes away starts or stops one."""
    tasks: dict[str, asyncio.Task] = {}
    specs: dict[str, dict] = {}

    try:
        async for _ in watch(db, "triggers", "kind=eq.file_watch"):
            try:
                current = {r["id"]: r["spec"] for r in await db.select("triggers", kind="file_watch", enabled=True)}
            except Exception:  # DB down: the next wake tries again
                log.exception("reading the file_watch triggers failed")
                continue
            await events.reconcile(tasks, specs, current, lambda i: _task(db, i))
            specs = current
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
