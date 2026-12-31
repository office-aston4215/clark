"""What every trigger kind shares: writing its event, reporting a trigger that cannot deliver (D-R), and the cursor
and check loop of the Google kinds."""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from clark.common.files import PathRefused, inside
from clark.kernel.events import emit as _emit
from clark.kernel.events import problem, solved
from clark.kernel.google import allowed_accounts
from clark.kernel.live import wake_loop
from clark.kernel.permissions import allowed_devices, allowed_paths

log = logging.getLogger("clark.trigger.events")

CHECK_SECONDS = 60 * 60  # the hourly watch check and safety read
PERMISSION_PROBLEM = "No permission for "  # the start of permitted's own problem text


async def spawn(tasks: dict[str, asyncio.Task], keys, make) -> None:
    """Starts `make(key)` for each key without a running task and returns: a stalled key holds up only itself
    (D-AV). Each task handles its own outcome; a finished task is dropped from `tasks`."""
    for key in keys:
        if key not in tasks or tasks[key].done():  # done but not yet reaped: start again, do not skip
            task = tasks[key] = asyncio.create_task(make(key))
            task.add_done_callback(functools.partial(reap, tasks, key))


async def reconcile(tasks: dict[str, asyncio.Task], old: dict[str, dict], new: dict[str, dict], make) -> None:
    """Makes `tasks` fit the rows' specs, by id: a row that went away or whose spec changed has its task cancelled and
    waited for, then every row in `new` without a task gets one."""
    stale = [i for i in tasks if i not in new or old.get(i) != new[i]]
    for i in stale:
        tasks[i].cancel()
    await asyncio.gather(*(tasks[i] for i in stale), return_exceptions=True)
    for i in stale:
        tasks.pop(i, None)
    await spawn(tasks, new, make)


class KeyWorker:
    """Runs work for woken keys (a Gmail account, a Calendar trigger), one task per key (D-AV): a key woken while its
    run is on runs once more after it, never twice at once. A failed run is logged and its key kept for `retry`."""

    def __init__(self, what: str):
        self.what = what
        self.tasks: dict[str, asyncio.Task] = {}
        self.woken: set[str] = set()  # keys woken that no run has taken yet
        self.failed: set[str] = set()  # keys whose last run failed

    async def wake(self, keys, work: Callable[[str], Awaitable[None]]) -> None:
        keys = list(keys)
        self.woken.update(keys)
        await spawn(self.tasks, keys, lambda key: self._run(key, work))

    async def retry(self, work: Callable[[str], Awaitable[None]]) -> None:
        failed, self.failed = self.failed, set()
        await self.wake(failed, work)

    async def _run(self, key: str, work: Callable[[str], Awaitable[None]]) -> None:
        while key in self.woken:
            self.woken.discard(key)
            self.failed.discard(key)
            try:
                await work(key)
            except Exception:  # reported by the work itself; `retry` or the next wake tries again
                log.exception("%s %s failed", self.what, key)
                self.failed.add(key)


def reap(tasks: dict[str, asyncio.Task], key: str, task: asyncio.Task) -> None:
    if tasks.get(key) is task:
        del tasks[key]
    if not task.cancelled() and task.exception():
        log.error("a trigger task for %s failed", key, exc_info=task.exception())


async def emit(db, trigger: dict, *, dedup: str, body: str, payload: dict, source: str | None = None) -> dict | None:
    """`kernel.events.emit`, with the Google kinds' permission check."""
    allowed = {"gmail": permitted, "calendar": permitted, "file_watch": folder_permitted}.get(trigger["kind"])
    return await _emit(db, trigger, dedup=dedup, body=body, payload=payload, allowed=allowed, source=source)


async def permitted(db, trigger: dict) -> bool:
    """For a gmail or calendar trigger: whether its Agent holds the account."""
    account = trigger["spec"]["account"]
    return await _held(db, trigger, account, "google_accounts", lambda agent: account in allowed_accounts(agent))


async def folder_permitted(db, trigger: dict) -> bool:
    """For a file_watch trigger: whether its folder still lies inside the Agent's permissions.paths (ruling 5)."""
    folder = trigger["spec"]["folder"]

    def holds(agent: dict) -> bool:
        try:
            inside(folder, allowed_paths(agent))
        except PathRefused:
            return False
        return True

    return await _held(db, trigger, folder, "paths", holds)


async def device_permitted(db, trigger: dict, there: set[str]) -> bool:
    """For a notification trigger: whether its Agent may use one of the phones and watches in `there`."""
    return await _held(
        db, trigger, "a phone or watch", "devices", lambda agent: not there.isdisjoint(allowed_devices(agent))
    )


async def _held(db, trigger: dict, what: str, permission: str, holds: Callable[[dict], bool]) -> bool:
    """Whether the trigger's Agent holds `what` (re-read: permissions may have changed). A lost permission is reported
    and takes the problem column over any other text (nothing is delivered while it stands); a restored one clears
    it."""
    agents = await db.select("agents", id=trigger["agent_id"])
    if not agents:
        return False  # the Agent is gone; its triggers go with it
    if holds(agents[0]):
        await clear(db, [trigger], PERMISSION_PROBLEM)
        return True
    await problem(
        db,
        trigger,
        f"{PERMISSION_PROBLEM}{what}: Agent '{agents[0]['slug']}' does not hold it in "
        f"permissions.{permission}; nothing is delivered until it is added back.",
        same=PERMISSION_PROBLEM,
    )
    return False


async def report(db, rows: list[dict], prefix: str, text: str, *replaces: str, same: str | None = None) -> None:
    """`text` (starting with `prefix`) on each row whose problem is free, already this source's, or starts with one of
    `replaces` (a broader text that must not hide this one). A standing text starting with `same` (default `prefix`)
    is the same run of failures: updated, not reported again. Each writer replaces or clears only its own text, so two
    sources never overwrite each other (every overwrite would be a new report to the superior)."""
    for row in rows:
        if row.get("problem") is None or row["problem"].startswith((prefix, *replaces)):
            await problem(db, row, text, prefix if same is None else same)


async def clear(db, rows: list[dict], prefix: str) -> None:
    """Clears only this source's problem: the text starting with `prefix`."""
    for row in rows:
        if (row.get("problem") or "").startswith(prefix):
            await solved(db, row)


async def rows(db, account: str | None = None, *, kind: str, **where) -> list[dict]:
    """The enabled triggers of a Google kind, oldest first, optionally of one account."""
    found = await db.select("triggers", order="created_at", kind=kind, enabled=True, **where)
    return [r for r in found if account is None or r["spec"]["account"] == account]


async def store_cursor(db, row: dict, **changes) -> bool:
    """Writes only the cursor column, and only when it changed. Compare-and-set: the write matches the cursor `row`
    was read with, so a read in flight never writes over a reset made meanwhile by enabling the trigger again (D-AR);
    the row is then left alone and False returned (every later store for this dict is skipped too). Both cursors go in
    the body: a watched folder's names every file, too long for a URL's filter."""
    cursor = {**row["cursor"], **changes}
    if cursor == row["cursor"]:
        return True
    if not await db.rpc("trigger_cursor_store", p_id=row["id"], p_old=row["cursor"], p_new=cursor):
        return False
    row["cursor"] = cursor
    return True


async def checks(db, kind: str, keep, read) -> None:
    """`keep(db)` on every change to a trigger of the kind (a new one is set up at once) and on the 30 s safety read;
    `read(db)` every hour as the safety net for a lost notification."""
    next_read = datetime.now(UTC)

    async def step() -> datetime:
        nonlocal next_read
        await keep(db)
        if datetime.now(UTC) >= next_read:
            next_read = datetime.now(UTC) + timedelta(seconds=CHECK_SECONDS)
            await read(db)
        return next_read

    await wake_loop(db, [("triggers", f"kind=eq.{kind}", None)], step, f"the {kind} check")
