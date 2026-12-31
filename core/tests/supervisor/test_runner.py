import asyncio
import contextlib
import ctypes
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta

import keyring
import pytest

from clark.common import logs
from clark.external import tunnel
from clark.kernel import proc
from clark.supervisor import processes, runner
from clark.supervisor.runner import Runner, single_instance

pytestmark = pytest.mark.db

WAIT = 45  # seconds; above live.SAFETY_READ_SECONDS, so a missed Realtime join still gets there
SLEEPER = [sys.executable, "-c", "import time; time.sleep(3600)"]
PREFIX = "agent:t-sup-"


class FakeRunner(Runner):
    """The real table, narrowed to this test's agents, each run as a sleeping fake process."""

    async def desired(self):
        return {name: SLEEPER for name in await super().desired() if name.startswith(PREFIX)}


async def until(check, timeout=WAIT):
    async with asyncio.timeout(timeout):
        while not (result := await check()):
            await asyncio.sleep(0.2)
    return result


@pytest.fixture
async def agents(db):
    made = []

    async def make(**cols):
        slug = f"t-sup-{uuid.uuid4().hex[:8]}"
        row = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False, **cols})
        made.append(row)
        return row

    yield make
    for row in made:
        await db.delete("agents", id=row["id"])  # cascades to its messages and tasks
        await db.delete("heartbeats", kind="process", id=f"agent:{row['slug']}")


@contextlib.asynccontextmanager
async def running(runner):
    task = asyncio.create_task(runner.run())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def alive(runner, name, other_than=None):
    async def check():
        proc = runner.procs.get(name)
        if proc and proc.returncode is None and proc.pid != other_than:
            return proc
        return None

    return check


async def test_desired_lists_enabled_agents_and_keep_alive(db, agents):
    on, off = await agents(enabled=True), await agents()
    hosted = await processes.desired(db, False)
    assert hosted[f"agent:{on['slug']}"][-3:] == ["clark.agent", "--agent", on["slug"]]
    assert f"agent:{off['slug']}" not in hosted
    assert not any(name.startswith("wsl:") for name in hosted)
    local = await processes.desired(db, True)
    assert local["wsl:clark-db"][:2] == ["wsl.exe", "-d"]


async def test_desired_includes_system(db):
    assert (await processes.desired(db, False))["system"] == [proc.child_python()[0], "-m", "clark.system"]


def test_fixed_has_tunnel_only_with_exe_and_token(monkeypatch, tmp_path):
    monkeypatch.setattr(processes, "server_argv", lambda: None)
    monkeypatch.setattr(keyring, "get_password", lambda service, name: "fake-token")
    assert "tunnel" not in processes.bootstrap(False)  # no exe
    monkeypatch.setattr(tunnel, "exe", lambda: tmp_path / "cloudflared-2026.12.0.exe")
    assert processes.bootstrap(False) == {"tunnel": tunnel.argv()}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: None)
    assert "tunnel" not in processes.bootstrap(False)  # no token


def test_fixed_has_llm_when_installed(monkeypatch):
    monkeypatch.setattr(processes, "server_argv", lambda: ["llama-server.exe", "--port", "56325"])
    assert processes.bootstrap(False) == {"llm": ["llama-server.exe", "--port", "56325"]}
    assert set(processes.bootstrap(True)) == {"wsl:clark-db", "llm"}


def test_fixed_without_runtime_has_no_llm(monkeypatch):
    monkeypatch.setattr(processes, "server_argv", lambda: None)
    assert "llm" not in processes.bootstrap(True)


async def test_dead_process_restarted(db, agents):
    agent = await agents(enabled=True)
    name = f"agent:{agent['slug']}"
    runner = FakeRunner(db, local=False)
    async with running(runner):
        first = await until(alive(runner, name))
        first.kill()
        second = await until(alive(runner, name, first.pid))
    assert second.pid != first.pid
    assert second.returncode is not None  # stopped with the runner


async def test_removed_agent_stopped(db, agents):
    agent = await agents(enabled=True)
    name = f"agent:{agent['slug']}"
    runner = FakeRunner(db, local=False)
    async with running(runner):
        proc = await until(alive(runner, name))
        await db.upsert("heartbeats", {"kind": "process", "id": name, "at": "now"})
        await db.update("agents", {"enabled": False}, id=agent["id"])

        async def stopped():
            beats = await db.select("heartbeats", kind="process", id=name)  # an Agent that is off is not down
            return proc.returncode is not None and name not in runner.procs and not beats

        await until(stopped)


async def test_an_agent_deleted_as_it_starts_leaves_no_files(db, agents, monkeypatch, tmp_path):
    """Deleted after the wake that started it read what should run, and before that wake read the rows."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(proc, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    agent = await agents(enabled=True)
    name = f"agent:{agent['slug']}"

    async def deleted_now(_):
        await db.delete("agents", id=agent["id"])

    monkeypatch.setattr(runner.llm, "report_missing", deleted_now)
    supervisor = FakeRunner(db, local=False)
    await supervisor._follow()
    out = logs.log_path(name).with_suffix(".out")
    await until(alive(supervisor, name))
    assert out.exists()
    await supervisor._follow()
    assert name not in supervisor.procs and not out.exists()


async def test_deleted_agent_logs_removed_once_stopped(db, agents, monkeypatch, tmp_path):
    """D-AS: the running process holds its .out file; the supervisor deletes it, the beat and the default workspace
    after the stop."""
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(proc, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    agent = await agents(enabled=True)
    home = tmp_path / "agents" / agent["slug"]
    home.mkdir(parents=True)
    name = f"agent:{agent['slug']}"
    out = logs.log_path(name).with_suffix(".out")
    runner = FakeRunner(db, local=False)
    async with running(runner):
        process = await until(alive(runner, name))
        assert out.exists()
        await db.upsert("heartbeats", {"kind": "process", "id": name, "at": "now"})
        await db.delete("agents", id=agent["id"])

        async def removed():
            beats = await db.select("heartbeats", kind="process", id=name)
            return process.returncode is not None and not out.exists() and not beats and not home.exists()

        await until(removed)


async def _claim(db, task):
    """What task_claim_stalled does to one row, done on this test's own task only."""
    (row,) = await db.select("tasks", id=task["id"])
    (row,) = await db.update("tasks", {"state": "open", "restarts": row["restarts"] + 1}, id=task["id"])
    return row


async def _setting(db, key):
    return (await db.select("settings", key=key))[0]["value"]


async def test_stalled_task_rewoken_and_reported_after_n(db, agents):
    agent = await agents(enabled=True)
    name = f"agent:{agent['slug']}"
    (core,) = await db.select("agents", human_channel=True)
    stall = await _setting(db, "tasks.stall_seconds")
    n = await _setting(db, "tasks.report_after_restarts")
    task = await db.insert("tasks", {"agent_id": agent["id"], "title": "stuck\x1b[2J\x07 here"})
    runner = FakeRunner(db, local=False)

    async with running(runner):
        proc = await until(alive(runner, name))
        # No process heartbeat: the agent's process counts as hung and is restarted.
        await runner.handle_stalled(await _claim(db, task), stall, n, await _now(db))
        restarted = await until(alive(runner, name, proc.pid))
        # A fresh process heartbeat: the agent is only woken, its process stays.
        await db.upsert("heartbeats", {"kind": "process", "id": name, "at": "now"})
        for _ in range(n):  # restarts goes to n + 1: the report comes once, at n
            await runner.handle_stalled(await _claim(db, task), stall, n, await _now(db))
        assert runner.procs[name].pid == restarted.pid
    (row,) = await db.select("tasks", id=task["id"])
    assert (row["restarts"], row["stall_reported"]) == (n + 1, True)
    (report,) = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
    assert "'stuck here'" in report["body"] and task["id"] in report["body"]
    assert not any(c < " " for c in report["body"])


async def test_unreported_task_past_n_is_reported(db, agents):
    """A report whose write failed earlier (flag still false) goes out at the next claim."""
    agent = await agents()
    n = await _setting(db, "tasks.report_after_restarts")
    task = await db.insert("tasks", {"agent_id": agent["id"], "title": "late", "restarts": n + 2})
    await db.upsert("heartbeats", {"kind": "process", "id": f"agent:{agent['slug']}", "at": "now"})
    runner = FakeRunner(db, local=False)
    await runner.handle_stalled(await _claim(db, task), await _setting(db, "tasks.stall_seconds"), n, await _now(db))
    assert len(await db.select("messages", from_agent=agent["id"], kind="error")) == 1


async def test_core_stall_reported_to_owner(db):
    """Core's own stalled task must not become an error to Core: that is one more task that stalls, reported in
    turn, each report quoting the last (2026-12-19: 1,360 tasks, titles of millions of characters)."""
    core = await db.core()
    n = await _setting(db, "tasks.report_after_restarts")
    task = await db.insert("tasks", {"agent_id": core["id"], "title": "x" * 1000, "restarts": n})
    await db.upsert("heartbeats", {"kind": "process", "id": f"agent:{core['slug']}", "at": "now"})
    before = {r["id"] for r in await db.select("messages", from_agent=core["id"])}
    await FakeRunner(db, local=False).handle_stalled(
        await _claim(db, task), await _setting(db, "tasks.stall_seconds"), n, await _now(db)
    )
    new = [r for r in await db.select("messages", from_agent=core["id"]) if r["id"] not in before]
    for row in new:
        await db.delete("message_content", id=row["id"])
    await db.delete("tasks", id=task["id"])
    (report,) = new
    assert (report["to_agent"], report["label"]) == (None, "report")
    assert task["id"] in report["body"] and len(report["body"]) < 400


class ExitingRunner(Runner):
    """This test's agents, each run as a process that exits at once with `code`."""

    def __init__(self, db, code: int):
        super().__init__(db, local=False)
        self.argv = [sys.executable, "-c", f"raise SystemExit({code})"]

    async def desired(self):
        return {name: self.argv for name in await super().desired() if name.startswith(PREFIX)}


@pytest.fixture
def starts(monkeypatch):
    """Names of every process start; restarts come 0.1 s after an exit."""
    spawn, started = runner._spawn, []

    async def counted(name, argv):
        started.append(name)
        return await spawn(name, argv)

    monkeypatch.setattr(runner, "_spawn", counted)
    monkeypatch.setattr(runner, "RESTART_DELAY_SECONDS", 0.1)
    return started


async def test_crash_looping_process_reported_once(db, agents, starts):
    agent = await agents(enabled=True)
    (core,) = await db.select("agents", human_channel=True)
    n = await _setting(db, "tasks.report_after_restarts")

    async def reports():
        return await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")

    async def exits(count):
        return len(starts) > count  # the next start comes only after `count` exits

    async with running(ExitingRunner(db, 1)):
        (report,) = await until(reports)
        assert len(starts) >= n
        await until(lambda: exits(n + 3))
    assert len(await reports()) == 1
    assert agent["slug"] in report["body"] and str(n) in report["body"]


async def test_core_crash_loop_reported_to_owner(db):
    """Core's own crash loop must not become an error to Core, which may never start to read it."""
    core = await db.core()
    before = {r["id"] for r in await db.select("messages", from_agent=core["id"])}
    await FakeRunner(db, local=False)._report_crashes(f"agent:{core['slug']}", 5)
    new = [r for r in await db.select("messages", from_agent=core["id"]) if r["id"] not in before]
    for row in new:
        await db.delete("message_content", id=row["id"])
    (report,) = new
    assert (report["to_agent"], report["label"]) == (None, "report")
    assert core["slug"] in report["body"] and "5 times" in report["body"]


async def test_clean_exits_are_not_failures(db, agents, starts):
    """An Agent exits 0 on purpose when its row changes: that is no crash loop."""
    agent = await agents(enabled=True)
    n = await _setting(db, "tasks.report_after_restarts")

    async def exits(count):
        return len(starts) > count

    async with running(ExitingRunner(db, 0)):
        await until(lambda: exits(n + 3))
        await asyncio.sleep(0.5)  # room for a report write, which must not come
    assert await db.select("messages", from_agent=agent["id"], kind="error") == []


async def test_cancelled_keeper_leaves_no_process(db):
    """Stopping a process while it is still being started must not leave it running."""
    marker = uuid.uuid4().hex
    argv = [sys.executable, "-c", f"import time; time.sleep(3600)  # {marker}"]
    runner = FakeRunner(db, local=False)
    for delay in (0, 0.001, 0.01, 0.05):
        await runner._apply({"t-sup-spawn": argv}, stop=True)
        await asyncio.sleep(delay)
        await runner._apply({}, stop=True)
    await asyncio.sleep(1)
    assert _command_lines(marker) == []


def _command_lines(marker: str) -> list[str]:
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*" + marker + "*' }"
        " | ForEach-Object { $_.CommandLine }"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True
    ).stdout
    return [line for line in out.splitlines() if "time.sleep" in line]


def test_single_instance_by_named_mutex():
    name = f"Global\\ClarkSupervisorTest-{uuid.uuid4().hex}"
    first = single_instance(name)
    assert first
    assert single_instance(name) is None  # already running
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(first))  # the first one ends
    again = single_instance(name)
    assert again
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(again))


def test_children_die_with_the_supervisor(tmp_path):
    """The supervisor's job object takes its children down when it dies, so a restarted
    supervisor never runs a second copy of an Agent."""
    pid_file = tmp_path / "child"
    parent = (
        "import subprocess, sys, time\n"
        "from clark.supervisor.runner import kill_children_on_exit\n"
        "kill_children_on_exit()\n"
        f"child = subprocess.Popen({SLEEPER!r})\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(3600)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", parent])
    try:
        deadline = datetime.now() + timedelta(seconds=30)
        while not pid_file.exists() or not pid_file.read_text():
            assert datetime.now() < deadline
            assert proc.poll() is None
            time.sleep(0.1)
        child = int(pid_file.read_text())
    finally:
        proc.kill()
        proc.wait()
    deadline = datetime.now() + timedelta(seconds=10)
    while _running(child):
        assert datetime.now() < deadline, "child outlived the supervisor"
        time.sleep(0.1)


def _running(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=True).stdout
    return str(pid) in out


async def _now(db):
    return datetime.fromisoformat(await db.rpc("db_now"))


def _recorder(killed):
    async def kill(pid):
        killed.append(pid)

    return kill


class FakeRunning:
    returncode = None
    pid = 424242

    def kill(self):
        pass


async def test_stale_alive_beat_restarts_process(db, monkeypatch):
    name = f"t-alive-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(processes, "FIXED", {name: processes.Proc(name, "x", alive=True)})
    killed = []
    monkeypatch.setattr(runner, "kill_tree_async", _recorder(killed))
    stall = await _setting(db, "tasks.stall_seconds")
    r = FakeRunner(db, local=False)
    r.procs[name] = FakeRunning()

    async def beat(age):
        at = datetime.fromisoformat(await db.rpc("db_now")) - timedelta(seconds=age)
        await db.upsert("heartbeats", {"kind": "alive", "id": name, "at": at.isoformat()})

    try:
        r._began[name] = time.monotonic() - 10  # no beat, started 10 s ago: not stale yet
        await r._sweep_alive(stall, await _now(db))
        assert killed == []
        await beat(1000)  # an old beat of the previous run, right after a start: not read yet
        await r._sweep_alive(stall, await _now(db))
        assert killed == []
        r._began[name] = time.monotonic() - 2000
        await beat(1)  # fresh
        await r._sweep_alive(stall, await _now(db))
        assert killed == [] and name not in r._stale
        await beat(1000)
        await r._sweep_alive(stall, await _now(db))
        assert killed == [FakeRunning.pid] and name in r._stale
    finally:
        await db.delete("heartbeats", kind="alive", id=name)


async def test_an_unlisted_process_has_no_beat_check_and_an_agent_its_process_beat(db, monkeypatch):
    agent = f"agent:t-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(processes, "FIXED", {"x-plain": processes.Proc("x-plain", "x")})
    killed = []
    monkeypatch.setattr(runner, "kill_tree_async", _recorder(killed))
    r = FakeRunner(db, local=False)
    r.procs["x-plain"] = r.procs[agent] = FakeRunning()
    r._began["x-plain"] = r._began[agent] = 0
    await db.upsert("heartbeats", {"kind": "process", "id": agent, "at": "now"})
    try:
        await r._sweep_alive(60, await _now(db))
        assert killed == []
        await r._sweep_alive(60, await _now(db) + timedelta(seconds=61))
        assert killed == [FakeRunning.pid] and set(r._stale) == {agent}
    finally:
        await db.delete("heartbeats", kind="process", id=agent)


async def test_a_members_crash_is_told_to_its_superior(db, agents):
    core = await db.core()
    boss = await agents(enabled=True, parent_id=core["id"])
    member = await agents(parent_id=boss["id"])
    await FakeRunner(db, local=False)._tell(member, "down")
    (row,) = await db.select("messages", from_agent=member["id"], kind="error")
    assert row["to_agent"] == boss["id"]
