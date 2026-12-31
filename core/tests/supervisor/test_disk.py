"""The disk watch: fakes, no database and no slow disk."""

import asyncio

import pytest

from clark.supervisor import disk
from clark.supervisor.disk import CALM_PROBES, SLOW_TICKS, DiskWatch, _write

TICK = 0.01


class Rig:
    def __init__(self):
        self.seconds, self.db_down, self.noted, self.told = 0, False, 0, 0
        self.watch = DiskWatch(self.write, self.note, self.tell_core, tick=TICK)

    async def write(self):
        await asyncio.sleep(self.seconds * TICK)

    async def note(self):
        if self.db_down:
            raise RuntimeError("db down")
        self.noted += 1

    async def tell_core(self):
        self.told += 1


async def test_a_disk_in_time_says_nothing():
    r = Rig()
    r.seconds = 1
    await r.watch.step()
    assert (r.noted, r.told) == (0, 0)


async def test_core_is_told_once_per_slow_spell(monkeypatch):
    monkeypatch.setattr(disk, "CALM_PROBES", 3)
    r = Rig()
    r.seconds = SLOW_TICKS * 3
    await r.watch.step()
    r.seconds = 0
    await r.watch.step()
    r.seconds = SLOW_TICKS * 3
    await r.watch.step()
    assert (r.noted, r.told) == (2, 1)
    r.seconds = 0
    for _ in range(3):  # calm long enough: the next slow write is a new spell
        await r.watch.step()
    r.seconds = SLOW_TICKS * 3
    await r.watch.step()
    assert (r.noted, r.told) == (3, 2)


async def test_told_when_the_database_answers_again():
    """The database stands still with the disk: what it could not take is kept, and sent once."""
    r = Rig()
    r.seconds, r.db_down = SLOW_TICKS * 3, True
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await r.watch.step()
    assert (r.noted, r.told) == (0, 0)
    r.seconds, r.db_down = 0, False
    await r.watch.step()
    await r.watch.step()
    assert (r.noted, r.told) == (1, 1)


async def test_a_write_that_fails_is_no_slow_disk():
    r = Rig()

    async def full():
        raise OSError("disk full")

    r.watch.write = full
    with pytest.raises(OSError):
        await r.watch.step()
    assert (r.noted, r.told) == (0, 0)


def test_the_probe_file_does_not_grow(tmp_path):
    for _ in range(2):
        _write(tmp_path / "disk-probe")
    assert (tmp_path / "disk-probe").stat().st_size == 4096
    assert CALM_PROBES * disk.PROBE_SECONDS == 3600
