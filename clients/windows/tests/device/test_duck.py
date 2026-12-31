"""Ducker with fake sessions and a recording `sleep`: other apps' audio goes to 0.2 of its own level and comes back."""

import asyncio
import json
import logging

import pytest

from clark.device.duck import DUCK_DOWN_MS, DUCK_LEVEL, DUCK_STEP_MS, DUCK_UP_MS, Ducker

ME = 4242


class FakeSession:
    def __init__(self, sid: str, level: float = 1.0, pid: int = 100):
        self.id, self.pid, self._level = sid, pid, level
        self.sets: list[float] = []
        self.broken = False  # its app quit mid-fade: every call raises

    @property
    def level(self) -> float:
        if self.broken:
            raise OSError("session gone")
        return self._level

    @level.setter
    def level(self, value: float) -> None:
        if self.broken:
            raise OSError("session gone")
        self._level = value
        self.sets.append(value)


class FakeSessions:
    def __init__(self, *sessions: FakeSession):
        self.sessions = list(sessions)
        self.created = None
        self.stopped = False

    def list(self):
        return list(self.sessions)

    def watch(self, created):
        self.created, self.stopped = created, False
        return lambda: setattr(self, "stopped", True)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "duck.json"


def make(path, *sessions, sleep=None):
    sleeps: list[float] = []

    async def record(seconds: float) -> None:
        sleeps.append(seconds)
        if sleep is not None:
            await sleep(seconds)

    fake = FakeSessions(*sessions)
    return Ducker(fake, sleep=record, path=path, pid=ME), fake, sleeps


async def test_down_saves_before_fade(path):
    a = FakeSession("a", 0.8)
    seen = []

    async def look(_):
        seen.append(json.loads(path.read_text()))

    ducker, _, _ = make(path, a, sleep=look)
    await ducker.down()
    assert seen[0] == {"a": pytest.approx(0.8)}  # its own level, on disk by the first step
    assert path.exists(), "a crash before up leaves the file for the next start"
    assert a.level == pytest.approx(0.8 * DUCK_LEVEL)


async def test_own_process_not_lowered(path):
    mine, other = FakeSession("mine", 1.0, pid=ME), FakeSession("other", 1.0)
    ducker, _, _ = make(path, mine, other)
    await ducker.down()
    assert mine.sets == [] and mine.level == 1.0
    assert json.loads(path.read_text()) == {"other": 1.0}


async def test_fade_steps_reach_level(path):
    a = FakeSession("a", 1.0)
    ducker, _, sleeps = make(path, a)
    await ducker.down()
    assert len(sleeps) == DUCK_DOWN_MS // DUCK_STEP_MS == 20
    assert len(a.sets) == 20 and a.sets[-1] == pytest.approx(0.2)  # DUCK_LEVEL (D-DO)
    assert a.sets == sorted(a.sets, reverse=True)
    sleeps.clear()
    a.sets.clear()
    await ducker.up()
    assert len(sleeps) == DUCK_UP_MS // DUCK_STEP_MS == 40
    assert len(a.sets) == 40 and a.sets[-1] == pytest.approx(1.0)


async def test_new_session_lowered(path):
    a, late = FakeSession("a", 1.0), FakeSession("late", 0.5)
    ducker, fake, _ = make(path, a)
    await ducker.down()
    assert fake.created is not None
    fake.created(late)
    await asyncio.sleep(0)
    assert late.level == pytest.approx(0.5 * DUCK_LEVEL)
    assert json.loads(path.read_text()) == {"a": 1.0, "late": 0.5}
    fake.sessions.append(late)
    await ducker.up()
    assert late.level == pytest.approx(0.5) and fake.stopped


async def test_up_skips_gone_sessions_and_deletes_file(path):
    a, gone, broken = FakeSession("a"), FakeSession("gone"), FakeSession("broken")
    ducker, fake, _ = make(path, a, gone, broken)
    await ducker.down()
    fake.sessions.remove(gone)  # its app quit
    broken.broken = True  # and this one fails mid-fade
    await ducker.up()
    assert a.level == pytest.approx(1.0)
    assert json.loads(path.read_text()) == {"broken": 1.0}, "a failed session stays on record; a gone one does not"


async def test_second_down_keeps_first_levels(path):
    a = FakeSession("a", 0.9)
    ducker, fake, _ = make(path, a)
    await ducker.down()
    b = FakeSession("b", 0.7)
    fake.sessions.append(b)
    await ducker.down()  # a new talk before up(): a is at 0.18 now, never saved as its own level
    assert json.loads(path.read_text()) == {"a": pytest.approx(0.9), "b": pytest.approx(0.7)}
    await ducker.up()
    assert a.level == pytest.approx(0.9) and b.level == pytest.approx(0.7)


async def test_up_cancels_running_down(path):
    a = FakeSession("a", 1.0)
    gate = asyncio.Event()

    async def hold(_):
        await gate.wait()

    ducker, _, _ = make(path, a, sleep=hold)
    down = asyncio.create_task(ducker.down())
    await asyncio.sleep(0.01)  # the first step is set, the fade waits
    assert not down.done()
    gate.set()
    await ducker.up()
    assert down.cancelled()  # not run to its end first
    assert a.level == pytest.approx(1.0) and not path.exists()


def test_restore_saved_at_start(path):
    a, other = FakeSession("a", DUCK_LEVEL), FakeSession("other", 0.33)
    path.write_text(json.dumps({"a": 0.75, "gone": 0.5}))
    ducker, _, _ = make(path, a, other)
    ducker.restore_saved()
    assert a.level == pytest.approx(0.75) and other.level == 0.33
    assert not path.exists()


def test_unreadable_file_deleted(path, caplog):
    path.write_text("{not json")
    ducker, _, _ = make(path, FakeSession("a"))
    with caplog.at_level(logging.WARNING, logger="clark.device"):
        ducker.restore_saved()
    assert not path.exists()
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_restore_skips_a_bad_session(path):
    bad, good = FakeSession("bad"), FakeSession("good", DUCK_LEVEL)
    bad.broken = True
    path.write_text(json.dumps({"bad": 1.0, "good": 0.6}))
    ducker, _, _ = make(path, bad, good)
    ducker.restore_saved()
    assert good.level == pytest.approx(0.6)
    assert json.loads(path.read_text()) == {"bad": 1.0}  # still on record for the next start


async def test_talk_replaced_while_down_fades(path):
    """voice.py: the old talk's up(), then the new talk's down(), within 400 ms of the first down() still fading."""
    a = FakeSession("a", 0.9)
    gate = asyncio.Event()

    async def hold(_):
        if not gate.is_set():
            await gate.wait()
        await asyncio.sleep(0)  # a step takes a turn of the loop, so overlapping tasks interleave

    ducker, _, _ = make(path, a, sleep=hold)
    first = asyncio.create_task(ducker.down())
    await asyncio.sleep(0.01)
    up = asyncio.create_task(ducker.up())
    second = asyncio.create_task(ducker.down())
    await asyncio.sleep(0.01)
    gate.set()
    await asyncio.gather(first, up, second, return_exceptions=True)
    assert json.loads(path.read_text()) == {"a": pytest.approx(0.9)}, "the record stays while the music is low"
    assert a.level == pytest.approx(0.9 * DUCK_LEVEL)
    await ducker.up()
    assert a.level == pytest.approx(0.9) and not path.exists()


async def test_failed_final_step_keeps_the_record(path):
    a, broken = FakeSession("a"), FakeSession("broken", 0.6)
    ducker, _, _ = make(path, a, broken)
    await ducker.down()
    broken.broken = True
    await ducker.up()
    assert a.level == pytest.approx(1.0)
    assert json.loads(path.read_text()) == {"broken": pytest.approx(0.6)}
    broken.broken = False  # the next start
    Ducker(FakeSessions(broken), path=path, pid=ME).restore_saved()
    assert broken.level == pytest.approx(0.6) and not path.exists()


def test_restore_keeps_file_when_listing_fails(path):
    class Failing(FakeSessions):
        def list(self):
            raise OSError("no endpoint")

    path.write_text(json.dumps({"a": 0.5}))
    Ducker(Failing(), path=path, pid=ME).restore_saved()
    assert json.loads(path.read_text()) == {"a": 0.5}


async def test_up_keeps_file_when_listing_fails(path):
    a = FakeSession("a")
    ducker, fake, _ = make(path, a)
    await ducker.down()

    def fail():
        raise OSError("no endpoint")

    fake.list = fail  # pyright: ignore[reportAttributeAccessIssue]
    await ducker.up()
    assert json.loads(path.read_text()) == {"a": 1.0}
