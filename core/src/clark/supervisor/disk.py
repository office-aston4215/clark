"""The disk watch: every few seconds a small write to the drive that holds the local database, flushed as the database
flushes its own. A drive that takes seconds for it stops the whole of Clark (docs/environment.md, "PGRST003"), and
nothing else says so: Windows only counts it."""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from clark.common.config import config_path
from clark.kernel.db import Db
from clark.kernel.proc import core_error

log = logging.getLogger(__name__)

PROBE_SECONDS = 10
TICK_SECONDS = 1
SLOW_TICKS = 5  # hours with a flush over 5 s held every stall of 2026-12-27 and 28, hours without held none
CALM_PROBES = 360  # an hour of probes in time ends the slow spell: the next slow one is told again


class DiskWatch:
    def __init__(
        self,
        write: Callable[[], Awaitable[object]],
        note: Callable[[], Awaitable[object]],
        tell_core: Callable[[], Awaitable[object]],
        tick: float = TICK_SECONDS,
    ):
        self.write, self.note, self.tell_core, self.tick = write, note, tell_core, tick
        self._calm: int | None = None  # probes in time since the last slow one; None outside a slow spell
        self._due: list[Callable[[], Awaitable[object]]] = []  # not in the database yet: it stands still with the disk

    async def _ticks(self) -> int:
        """How many ticks the write took. Counted, not read off a clock: while the computer sleeps no tick passes."""
        writing, ticks = asyncio.ensure_future(self.write()), 0
        try:
            while not (await asyncio.wait({writing}, timeout=self.tick))[0]:
                ticks += 1
                if ticks == SLOW_TICKS:
                    log.warning("the disk has not finished a small write for %d s", ticks)
            writing.result()
        finally:
            writing.cancel()
        return ticks

    async def step(self) -> None:
        ticks = await self._ticks()
        if ticks >= SLOW_TICKS:
            log.warning("the disk took %d s for a small write", ticks)
            if self.note not in self._due:
                self._due.append(self.note)
            if self._calm is None:
                self._due.append(self.tell_core)
            self._calm = 0
        elif self._calm is not None:
            self._calm += 1
            if self._calm >= CALM_PROBES:
                log.info("the disk writes in time again")
                self._calm = None
        while self._due:  # one that fails stays, and the next step tries again
            await self._due[0]()
            self._due.pop(0)

    async def run(self) -> None:
        failed = False
        while True:
            try:
                await self.step()
                failed = False
            except Exception as e:  # noqa: BLE001 - a full disk, or no database: one line until it works again
                if not failed:
                    log.warning("disk watch step failed: %s", type(e).__name__)
                failed = True
            await asyncio.sleep(PROBE_SECONDS)


def _write(path: Path) -> None:
    with path.open("wb") as f:
        f.write(b"\0" * 4096)
        f.flush()
        os.fsync(f.fileno())


def local_disk(db: Db) -> DiskWatch:
    # ponytail: the drive of %LOCALAPPDATA%, where WSL keeps its disks unless the owner moved the distro
    path = config_path().with_name("disk-probe")
    drive = path.drive

    async def note() -> None:
        await db.upsert("heartbeats", {"kind": "disk", "id": "slow", "at": "now"})

    async def tell_core() -> None:  # no numbers: the same text is not sent twice while the first one waits
        await core_error(
            db,
            f"Drive {drive} of the Main Computer is slow: a small write took {SLOW_TICKS} seconds or "
            "more. Clark's database is on it and stands still meanwhile. Tell the owner to look in "
            "Task Manager for the program that uses the disk most before restarting the computer: a "
            "restart may end the slowness but hides its cause.",
        )

    return DiskWatch(lambda: asyncio.to_thread(_write, path), note, tell_core)
