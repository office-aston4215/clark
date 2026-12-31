"""Child output is bounded, and a sweep neither re-reads the clock nor blocks the loop.
No database: these use fakes (test_runner.py is db-marked as a whole)."""

import asyncio
import contextlib
import sys
import time
from datetime import datetime, timedelta

from clark.common import logs
from clark.kernel import proc
from clark.supervisor import processes, runner
from clark.supervisor.runner import Runner

NOW = datetime(2026, 1, 1, 12, 0, 0)
OLD = (NOW - timedelta(seconds=1000)).isoformat()


class FakeRunning:
    returncode = None
    pid = 424242

    def kill(self):
        pass


class FakeDb:
    def __init__(self, devices=0):
        self.clock_reads, self.devices = 0, devices

    async def setting(self, key):
        return 60

    async def rpc(self, name, **kw):
        if name == "db_now":
            self.clock_reads += 1
            return NOW.isoformat()
        return []

    async def select(self, table, **kw):
        if table == "device_sessions":
            return [{"agent_id": i} for i in range(self.devices)]
        if table == "agents":
            return [{"id": i, "slug": f"a{i}"} for i in range(self.devices)]
        return [{"at": OLD}]  # every heartbeat is stale

    async def update(self, *a, **kw):
        pass


def stale_runner(monkeypatch, db, n):
    names = [f"x{i}" for i in range(n)]
    monkeypatch.setattr(processes, "FIXED", {k: processes.Proc(k, "x", alive=True) for k in names})
    r = Runner(db, local=False)
    for k in names:
        r.procs[k], r._began[k] = FakeRunning(), 0
    return r


async def test_a_process_its_setting_turned_off_leaves_no_beat(monkeypatch):
    """Home would list it as down."""
    deleted = []

    class Db(FakeDb):
        async def delete(self, table, **eq):
            deleted.append((table, eq))

    async def nothing(db):
        pass

    async def stopped(desired, stop):
        return ["mcp-host", "tunnel"]

    monkeypatch.setattr(runner.llm, "report_missing", nothing)
    r = Runner(Db(), local=False)
    monkeypatch.setattr(r, "desired", lambda: asyncio.sleep(0, {}))
    monkeypatch.setattr(r, "_apply", stopped)
    await r._follow()
    assert deleted == [("heartbeats", {"kind": "process", "id": "mcp-host"})]


async def test_child_output_rotates(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(runner, "LOG_ROTATE_BYTES", 20_000)
    code = "import sys; [sys.stdout.write('o' * 99 + '\\n') or sys.stderr.write('e' * 99 + '\\n') for _ in range(300)]"
    runner._sink("agent:rot")  # opened by the keeper in real runs
    p = await runner._spawn("agent:rot", [sys.executable, "-c", code])
    await p.wait()
    await p.pump  # EOF
    runner._close_sink("agent:rot")
    out = logs.log_path("agent:rot").with_suffix(".out")
    assert out.exists() and out.with_name("agent-rot.out.1").exists()
    assert all(f.stat().st_size <= 20_000 for f in tmp_path.iterdir())


async def test_restarts_share_one_handler(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    runner._sink("agent:one")
    a = await runner._spawn("agent:one", [sys.executable, "-c", "print('a')"])
    b = await runner._spawn("agent:one", [sys.executable, "-c", "print('b')"])  # a's pump may still be running
    await asyncio.gather(a.wait(), b.wait(), a.pump, b.pump)
    assert list(runner._sinks) == ["agent:one"]
    assert sorted(logs.log_path("agent:one").with_suffix(".out").read_text().split()) == ["a", "b"]
    runner._close_sink("agent:one")
    assert runner._sinks == {}


async def test_keeper_cancelled_while_starting_leaks_no_handler(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    gate, real = asyncio.Event(), asyncio.create_subprocess_exec

    async def held(*a, **k):  # a start still in flight when the keeper is cancelled
        await gate.wait()
        return await real(*a, **k)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", held)
    r = Runner(FakeDb(), local=False)
    code = "import time; print('hi', flush=True); time.sleep(30)"
    keeper = asyncio.create_task(r._keep("agent:cx", [sys.executable, "-c", code]))
    await asyncio.sleep(0.05)  # `_spawn` holds the sink and waits in the start
    keeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await keeper
    gate.set()
    await asyncio.sleep(1)  # the late start finishes, finds the sink gone, kills the child
    assert runner._sinks == {}
    assert logs.log_path("agent:cx").with_suffix(".out").read_text() == ""  # nothing pumped into a closed handler


async def test_pump_keeps_draining_after_a_write_fails():
    class Flaky:
        def __init__(self):
            self.got = []

        def emit(self, record):
            if not self.got and not hasattr(self, "failed"):
                self.failed = True
                raise OSError("disk")
            self.got.append(record.msg)

    stream = asyncio.StreamReader()
    sink = Flaky()
    pump = asyncio.create_task(runner._pump(stream, sink))
    stream.feed_data(b"one")
    await asyncio.sleep(0.05)  # read as its own chunk
    stream.feed_data(b"two")
    stream.feed_eof()
    await pump
    assert sink.got == ["two"]  # the first chunk was lost, the pipe still drained to EOF


async def test_sweep_reads_clock_once(monkeypatch):
    db = FakeDb(devices=2)
    r = stale_runner(monkeypatch, db, 3)

    async def kill(pid):
        pass

    monkeypatch.setattr(runner, "kill_tree_async", kill)
    monkeypatch.setattr(runner, "kill_tree", lambda pid: None)
    await r.sweep()
    assert db.clock_reads == 1


async def test_sweep_does_not_block_loop(monkeypatch):
    r = stale_runner(monkeypatch, FakeDb(), 1)

    async def slow_kill(pid):
        await asyncio.sleep(1)

    monkeypatch.setattr(runner, "kill_tree_async", slow_kill)
    monkeypatch.setattr(runner, "kill_tree", lambda pid: time.sleep(1))  # what a synchronous taskkill does
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    t = asyncio.create_task(ticker())
    await r.sweep()
    t.cancel()
    assert ticks >= 10


async def _output(monkeypatch, tmp_path, name, argv) -> str:
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    runner._sink(name)
    p = await asyncio.wait_for(runner._spawn(name, argv), 30)
    await asyncio.wait_for(p.wait(), 30)
    await asyncio.wait_for(p.pump, 30)
    runner._close_sink(name)
    return logs.log_path(name).with_suffix(".out").read_text(encoding="utf-8")


async def test_spawn_passes_child_env(monkeypatch, tmp_path):
    monkeypatch.setattr(processes, "child_env", lambda name: {"CLARK_TEST_CHILD": "yes"} if name == "tunnel" else None)
    code = "import os; print('v=' + str(os.environ.get('CLARK_TEST_CHILD')))"
    assert "v=yes" in await _output(monkeypatch, tmp_path, "tunnel", [sys.executable, "-c", code])
    assert "v=None" in await _output(monkeypatch, tmp_path, "agent:env", [sys.executable, "-c", code])


async def test_python_children_use_base_interpreter(monkeypatch, tmp_path):
    exe, env = proc.child_python()
    assert exe == sys._base_executable and exe.lower().endswith("python.exe")
    assert env["__PYVENV_LAUNCHER__"].lower().endswith("python.exe")

    class NoRows:
        async def select(self, *a, **k):
            return [{"slug": "core"}]

    table = await processes.desired(NoRows(), False)  # pyright: ignore[reportArgumentType]
    assert table["agent:core"][0] == exe and table["memory"][0] == exe
    code = "import sys, supabase; print('prefix=' + sys.prefix)"  # the venv's packages import under the base python.exe
    assert f"prefix={sys.prefix}" in await _output(monkeypatch, tmp_path, "agent:py", [exe, "-c", code])


class BeatDb(FakeDb):
    """One `alive` beat of a given age (None: none yet), and the reports written."""

    def __init__(self, age):
        super().__init__()
        self.age, self.reports = age, []

    async def setting(self, key):
        return 3 if key == "tasks.report_after_restarts" else 60

    async def select(self, table, **kw):
        return [] if self.age is None else [{"at": (NOW - timedelta(seconds=self.age)).isoformat()}]

    async def core(self):
        return {"id": "core"}

    async def insert(self, table, row):
        self.reports.append(row["body"])


async def test_a_loading_process_is_not_hung(monkeypatch):
    """2026-12-23: `voice` loaded its models for over `tasks.stall_seconds` on a busy computer and was killed at every
    start. Until the first beat of this run (an older one is the previous run's) the limit is START_SECONDS."""
    killed = []

    async def kill(proc):
        killed.append(proc)

    monkeypatch.setattr(runner, "_kill", kill)
    limit = runner.START_SECONDS
    for age, up, hung in [
        (None, 200, False),
        (900, 200, False),  # loading: no beat, or only the previous run's
        (None, limit + 1, True),
        (9000, limit + 1, True),  # it never came up
        (100, 200, True),
        (10, 200, False),  # it has beaten in this run: the usual limit
    ]:
        r = stale_runner(monkeypatch, BeatDb(age), 1)
        r._began["x0"] = time.monotonic() - up
        killed.clear()
        await r._sweep_alive(60, NOW)
        assert bool(killed) == hung, (age, up)


async def test_only_hangs_soon_after_the_start_are_failures_in_a_row(monkeypatch, tmp_path):
    """2026-12-23: three kills after hours of healthy work were reported as "exited soon after starting"."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(runner, "RESTART_DELAY_SECONDS", 0)

    async def reports(healthy):
        db = BeatDb(None)
        r, starts = Runner(db, local=False), []

        class Killed:
            pid, returncode = 1, 1

            async def wait(self):
                r._stale["x"] = healthy  # as the sweep leaves it: seconds from the start to the last beat
                return 1

        async def spawn(name, argv):
            starts.append(name)
            return Killed()

        monkeypatch.setattr(runner, "_spawn", spawn)
        task = asyncio.create_task(r._keep("x", []))
        async with asyncio.timeout(5):
            while len(starts) < 6:
                await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return db.reports

    assert await reports(3600) == []
    (body,) = await reports(5)
    assert "3 times" in body and "stopped answering" in body


class Exited:
    pid, returncode = 1, 1

    def __init__(self, code=1):
        self.returncode = code

    async def wait(self):
        return self.returncode


async def _delays(monkeypatch, tmp_path, count, code=1, runs=()):
    """The pauses `_keep` makes between the starts of a process that runs `runs` seconds (0 past its end) and exits."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    now, pauses, starts = [1000.0], [], []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        pauses.append(seconds)
        await real_sleep(0)

    async def spawn(name, argv):
        starts.append(name)
        return Exited(code)

    async def wait(self):
        now[0] += runs[len(starts) - 1] if len(starts) <= len(runs) else 0
        return self.returncode

    monkeypatch.setattr(Exited, "wait", wait)
    monkeypatch.setattr(runner, "_spawn", spawn)
    monkeypatch.setattr(runner.asyncio, "sleep", sleep)
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    keeper = asyncio.create_task(Runner(BeatDb(None), local=False)._keep("agent:d", []))
    while len(pauses) < count:
        await real_sleep(0)
    keeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await keeper
    return pauses[:count]


async def test_a_crash_loop_restarts_ever_slower_and_never_stops(monkeypatch, tmp_path):
    assert await _delays(monkeypatch, tmp_path, 8) == [1, 2, 4, 8, 16, 30, 30, 30]


async def test_a_run_that_held_or_a_clean_exit_restarts_at_once(monkeypatch, tmp_path):
    assert await _delays(monkeypatch, tmp_path, 5, runs=(0, 0, 31, 0)) == [1, 2, 1, 2, 4]
    assert await _delays(monkeypatch, tmp_path, 4, code=0) == [1, 1, 1, 1]


async def test_a_database_that_hangs_does_not_delay_a_restart(monkeypatch, tmp_path):
    """The WSL keep-alive holds the database up: its restart cannot wait for an answer of that database."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(runner, "RESTART_DELAY_SECONDS", 0)
    starts = []

    class Hangs(FakeDb):
        async def setting(self, key):
            await asyncio.Event().wait()

    async def spawn(name, argv):
        starts.append(name)
        return Exited()

    monkeypatch.setattr(runner, "_spawn", spawn)
    keeper = asyncio.create_task(Runner(Hangs(), local=False)._keep("wsl:x", []))
    async with asyncio.timeout(5):
        while len(starts) < 5:
            await asyncio.sleep(0)
    keeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await keeper


async def test_any_failed_start_is_tried_again(monkeypatch, tmp_path):
    """2026-12-29: only OSError was caught. A keyring error while reading the tunnel's token ended its keeper for
    good."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(runner, "RESTART_DELAY_SECONDS", 0)
    tries = []

    def env(name):
        tries.append(name)
        raise RuntimeError("keyring")

    monkeypatch.setattr(processes, "child_env", env)
    keeper = asyncio.create_task(Runner(FakeDb(), local=False)._keep("tunnel", [sys.executable]))
    async with asyncio.timeout(5):
        while len(tries) < 3 and not keeper.done():
            await asyncio.sleep(0)
    assert not keeper.done()
    keeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await keeper


async def test_the_first_read_does_not_wait_for_realtime(monkeypatch):
    """The database-listed processes start as soon as the database answers, tried again until it does."""
    monkeypatch.setattr(runner, "FIRST_READ_SECONDS", 0)
    reads, applied = [], asyncio.Event()

    async def never(*a, **k):
        await asyncio.Event().wait()
        yield

    async def desired(self):
        reads.append(1)
        if len(reads) < 3:
            raise OSError("not up yet")
        return {}

    async def apply(self, desired, stop):
        applied.set()
        return []

    monkeypatch.setattr(runner, "watch", never)
    monkeypatch.setattr(Runner, "desired", desired)
    monkeypatch.setattr(Runner, "_apply", apply)
    follow = asyncio.create_task(Runner(FakeDb(), local=False)._follow_agents())
    async with asyncio.timeout(5):
        await applied.wait()
    follow.cancel()


def _kills(monkeypatch) -> list:
    killed = []

    async def kill(proc):
        killed.append(proc)

    monkeypatch.setattr(runner, "_kill", kill)
    return killed


def _agent_runner(db, up: float) -> Runner:
    r = Runner(db, local=False)
    r.procs["agent:core"], r._began["agent:core"] = FakeRunning(), time.monotonic() - up
    return r


async def test_an_idle_agent_that_stopped_beating_is_restarted(monkeypatch):
    """2026-12-29: only the fixed processes were watched, and a claimed task led to an Agent's process only while one
    ran. An idle Core whose loop hung answered nobody until a person restarted it."""
    killed = _kills(monkeypatch)
    for age, up, hung in [(100, 200, True), (10, 200, False), (None, 200, False), (900, 200, False)]:
        killed.clear()
        await _agent_runner(BeatDb(age), up)._sweep_alive(60, NOW)
        assert bool(killed) == hung, (age, up)


class ClockDb(BeatDb):
    """The database's clock, set by the test, and one running task of the Agent that every sweep finds stalled."""

    now = NOW

    async def rpc(self, name, **kw):
        if name == "db_now":
            return self.now.isoformat()
        return [{"id": "t", "agent_id": "a", "title": "t", "restarts": 0, "stall_reported": False}]

    async def select(self, table, **kw):
        if table == "agents":
            return [{"id": "a", "slug": "core"}]
        return [{"at": (self.now - timedelta(seconds=self.age)).isoformat()}]


async def test_the_first_sweep_after_an_outage_judges_nobody(monkeypatch):
    """While the database was away, or this computer asleep, no beat could be written: every healthy process looks
    hung until it has beaten again."""
    killed, db = _kills(monkeypatch), ClockDb(1)
    r = _agent_runner(db, 5000)
    await r.sweep()
    assert killed == []
    db.now, db.age = NOW + timedelta(seconds=900), 890
    await r.sweep()
    assert killed == []
    db.now += timedelta(seconds=runner.SWEEP_SECONDS)
    db.age += runner.SWEEP_SECONDS  # it did not beat again: it hangs
    await r.sweep()
    assert len(killed) == 1  # once, though its running task stalled too
