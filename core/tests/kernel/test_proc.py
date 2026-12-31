import asyncio
import contextlib
import logging
import re
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from clark.common import logs
from clark.kernel import proc


@pytest.mark.db
async def test_process_beats(db):
    name = f"test:{uuid.uuid4().hex[:12]}"
    seen = []

    async def main(own):
        assert isinstance(own, type(db))  # the process's one Db is handed to main
        async with asyncio.timeout(5):
            while not seen:
                await asyncio.sleep(0.05)
                seen.extend(await own.select("heartbeats", kind="process", id=name))

    try:
        await proc._run(name, main)
    finally:
        await db.delete("heartbeats", kind="process", id=name)
    assert len(seen) == 1


def _child_pids(pid: int) -> list[int]:
    out = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f'(Get-CimInstance Win32_Process -Filter "ParentProcessId={pid}").ProcessId',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [int(x) for x in out.split()]


def _alive(pid: int) -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], check=False, capture_output=True, text=True
    ).stdout
    return str(pid) in out


def test_child_python_is_the_base_console_interpreter_with_the_venv_launcher(monkeypatch, tmp_path):
    """One process per child: the base python.exe (never pythonw.exe) pointed at the venv through the launcher
    variable; python.exe gives a hidden console that the child's own console children (claude.exe) inherit."""
    monkeypatch.setattr(proc.sys, "_base_executable", str(tmp_path / "base" / "pythonw.exe"))
    monkeypatch.setattr(proc.sys, "executable", str(tmp_path / "venv" / "pythonw.exe"))
    assert proc.child_python() == (
        str(tmp_path / "base" / "python.exe"),
        {"__PYVENV_LAUNCHER__": str(tmp_path / "venv" / "python.exe")},
    )


def test_kill_tree_survives_taskkill_launch_failure(monkeypatch):
    def boom(*a, **k):
        raise OSError("no taskkill")

    monkeypatch.setattr(subprocess, "run", boom)
    proc.kill_tree(123456789)  # returns normally so the caller's fallback runs


def test_kill_tree_logs_nonzero_exit(caplog):
    with caplog.at_level("WARNING", logger=proc.log.name):
        proc.kill_tree(2_000_000_000)  # no such process: taskkill exits nonzero
    assert "taskkill" in caplog.text


async def test_kill_tree_kills_grandchild():
    shell = await asyncio.create_subprocess_shell('cmd /c "ping -n 60 127.0.0.1 >nul"')
    try:
        for _ in range(50):  # cmd -> cmd -> ping: poll until the tree exists
            kids = _child_pids(shell.pid)
            for k in list(kids):
                kids += _child_pids(k)
            if len(kids) >= 2:
                break
            await asyncio.sleep(0.2)
        assert len(kids) >= 2
        proc.kill_tree(shell.pid)
        await shell.wait()
        async with asyncio.timeout(10):  # an ended process may be listed a little longer; the ping runs for 60 s
            while any(_alive(k) for k in kids):
                await asyncio.sleep(0.05)
    finally:
        if shell.returncode is None:
            shell.kill()


def test_remove_logs_deletes_both_and_keeps_an_open_one(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    log, out = logs.log_path("agent:gone"), logs.log_path("agent:gone").with_suffix(".out")
    log.write_text("x")
    out.write_text("y")
    other = logs.log_path("agent:kept")
    other.write_text("z")
    proc.remove_logs("agent:gone")
    assert not log.exists() and not out.exists() and other.exists()
    proc.remove_logs("agent:gone")  # nothing there: no error
    with open(other):  # held open (Windows refuses the delete): kept, no error
        proc.remove_logs("agent:kept")
    assert other.exists()


@pytest.fixture
def roots(monkeypatch, tmp_path):
    """Clark's data/agents, data/logs and Claude Code's config dir, all under tmp_path."""
    monkeypatch.setattr(proc, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    (tmp_path / "logs").mkdir()

    def folder(path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        (path / "f.txt").write_text("x")
        return path

    def sessions_of(path) -> Path:  # the CLI's naming: every non-alphanumeric character of the cwd becomes '-'
        return folder(tmp_path / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(path)))

    return tmp_path, folder, sessions_of


def test_remove_agent_files_removes_the_default_folder_and_only_its_sessions(roots):
    tmp, folder, sessions_of = roots
    mine, other = folder(tmp / "agents" / "a"), folder(tmp / "agents" / "b")
    my_sessions, other_sessions = sessions_of(mine), sessions_of(other)
    owner_sessions = folder(tmp / "claude" / "projects" / "D--projects-clark")
    proc.remove_agent_files({"slug": "a", "workspace": None})
    assert not mine.exists() and not my_sessions.exists()
    assert other.exists() and other_sessions.exists() and owner_sessions.exists()


def test_remove_agent_files_default_given_explicitly_in_another_case(roots):
    tmp, folder, _ = roots
    mine = folder(tmp / "agents" / "a")
    proc.remove_agent_files({"slug": "a", "workspace": str(mine).upper()})
    assert not mine.exists()


def test_remove_agent_files_keeps_a_custom_workspace(roots):
    tmp, folder, sessions_of = roots
    own = folder(tmp / "own")
    own_sessions = sessions_of(own)
    inside = folder(tmp / "agents" / "c" / "sub")  # a custom workspace inside the default path
    proc.remove_agent_files({"slug": "x", "workspace": str(own)})
    proc.remove_agent_files({"slug": "c", "workspace": str(inside)})
    assert own.exists() and own_sessions.exists() and inside.exists()


def test_remove_agent_files_never_leaves_data_agents(roots):
    tmp, folder, _ = roots
    folder(tmp / "agents")
    proc.remove_agent_files({"slug": "..", "workspace": None})
    assert (tmp / "agents" / "f.txt").exists()


def test_remove_agent_files_leaves_a_file_in_use(roots):
    tmp, folder, _ = roots
    mine = folder(tmp / "agents" / "a")
    with open(mine / "f.txt"):  # Windows refuses the delete: logged and left, no error
        proc.remove_agent_files({"slug": "a", "workspace": None})
    assert (mine / "f.txt").exists()
    proc.remove_agent_files({"slug": "a", "workspace": None})  # the supervisor's pass after the stop
    assert not mine.exists()


def test_log_rotates_and_keeps_ten(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(logs, "LOG_ROTATE_BYTES", 100)
    root = logging.getLogger()
    saved = root.handlers[:]
    root.handlers.clear()  # basicConfig does nothing while the root has handlers (pytest's)
    try:
        logs.start_logging("rot")
        for i in range(200):
            logging.getLogger("t").info("record %03d %s", i, "x" * 40)
    finally:
        for h in root.handlers:
            h.close()
        root.handlers[:] = saved
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["rot.log", *(f"rot.log.{i}" for i in range(1, 11))])


def test_remove_logs_removes_rotated(monkeypatch, tmp_path):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    for n in ["a.log", "a.out", *(f"a.log.{i}" for i in range(1, 11)), "ab.log"]:
        (tmp_path / n).touch()
    proc.remove_logs("a")
    assert [p.name for p in tmp_path.iterdir()] == ["ab.log"]


async def test_once_per_run_reports_the_first_failure_of_each_run():
    once, sent = proc.OncePerRun(), []

    async def send():
        sent.append(len(sent))

    async def lost():
        raise OSError("the write failed")

    with pytest.raises(OSError):
        await once.failed(lost)  # a lost report leaves the run unreported
    await once.failed(send)
    await once.failed(send)
    assert sent == [0]
    once.ok()
    await once.failed(send)
    assert sent == [0, 1]  # a new run reports again


@pytest.mark.db
async def test_core_error_once_while_the_same_error_waits(db):
    """A process that restarts (a pause, a crash) loses its OncePerRun: the same error must not become a second Core
    task while the first still waits. Once its task closed, the error is new again."""
    core = await db.core()
    body = f"test error {uuid.uuid4().hex}"

    async def mine():
        return await db.select("messages", order="created_at", body=body, to_agent=core["id"])

    task = None
    try:
        await proc.core_error(db, body)
        await proc.core_error(db, body)  # untaken: no second message
        assert len(await mine()) == 1
        origin = (await mine())[0]["id"]
        task = await db.insert("tasks", {"agent_id": core["id"], "title": body, "origin_message_id": origin})
        await proc.core_error(db, body)  # taken, its task still open
        assert len(await mine()) == 1
        await db.update("tasks", {"state": "done", "result": {}}, id=task["id"])
        await proc.core_error(db, body)  # its task closed: reported again
        assert len(await mine()) == 2
    finally:
        if task:
            await db.delete("tasks", id=task["id"])
        for m in await mine():
            await db.delete("message_content", id=m["id"])


@pytest.mark.db
async def test_alive_writes_its_own_kind(db):
    name = f"test:{uuid.uuid4().hex[:12]}"
    try:
        proc.alive(name)
        proc.alive(name)  # marked twice, written once by the next beat
        task = asyncio.create_task(proc._heartbeat(db, name))
        async with asyncio.timeout(5):
            while not await db.select("heartbeats", kind="alive", id=name):
                await asyncio.sleep(0.05)
        task.cancel()
        assert len(await db.select("heartbeats", kind="alive", id=name)) == 1
        assert len(await db.select("heartbeats", kind="process", id=name)) == 1
    finally:
        await db.delete("heartbeats", kind="alive", id=name)
        await db.delete("heartbeats", kind="process", id=name)


async def test_heartbeat_and_alive_one_upsert(monkeypatch):
    monkeypatch.setattr(proc, "HEARTBEAT_SECONDS", 0.01)
    writes = []

    async def upsert(table, rows, on_conflict=""):
        writes.append([(r["kind"], r["id"]) for r in (rows if isinstance(rows, list) else [rows])])

    db = SimpleNamespace(upsert=upsert)
    proc.alive("p")  # the work path says the alive beat is due
    task = asyncio.create_task(proc._heartbeat(db, "p"))
    async with asyncio.timeout(5):
        while len(writes) < 4:
            await asyncio.sleep(0.01)
    task.cancel()
    assert writes[0] == [("process", "p"), ("alive", "p")]  # one upsert of two rows
    assert all(w == [("process", "p")] for w in writes[1:])  # not due again until marked


async def test_an_alive_mark_made_during_the_write_is_kept(monkeypatch):
    """The probe and the heartbeat run on the same period: a mark that lands while the beat is written goes out with
    the next one. Lost, a healthy process was killed as hung (2026-12-23: ui-api, device-link, computer-use)."""
    monkeypatch.setattr(proc, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(proc, "_alive_due", set())
    writes = []

    async def upsert(table, rows):
        writes.append([r["kind"] for r in rows])
        proc.alive("p")  # the probe's answer comes during every write
        if len(writes) == 3:
            raise RuntimeError("DB down")  # a failed write keeps its mark too

    task = asyncio.create_task(proc._heartbeat(SimpleNamespace(upsert=upsert), "p"))
    async with asyncio.timeout(5):
        while len(writes) < 6:
            await asyncio.sleep(0.01)
    task.cancel()
    assert writes[0] == ["process"] and all(w == ["process", "alive"] for w in writes[1:6])


async def probe_round(monkeypatch, answers: dict[str, int]) -> list[str]:
    """One round of `self_probe` against fake listeners: the beats it wrote."""
    beats = []
    transport = httpx.MockTransport(lambda request: httpx.Response(answers[str(request.url)]))

    def alive(name):
        beats.append(name)

    async def stop(seconds):
        raise asyncio.CancelledError  # the round's sleep ends the loop

    monkeypatch.setattr(proc, "alive", alive)  # proc's own name only
    with pytest.raises(asyncio.CancelledError):
        await proc.self_probe("memory", list(answers), client=httpx.AsyncClient(transport=transport), sleep=stop)
    return beats


async def test_self_probe_beats_only_when_every_listener_answers(monkeypatch):
    assert await probe_round(monkeypatch, {"http://a/alive": 200, "http://b/alive": 200}) == ["memory"]
    assert await probe_round(monkeypatch, {"http://a/alive": 200, "http://b/alive": 404}) == []


async def test_a_process_beats_while_idle_during_a_long_await_and_a_blocking_tool(monkeypatch):
    """What the supervisor judges an Agent by: the beat needs the event loop only, not work and not its end."""
    monkeypatch.setattr(proc, "HEARTBEAT_SECONDS", 0.02)
    beats = []

    async def upsert(table, rows):
        beats.append(rows)

    async def connect(cfg, actor):
        return SimpleNamespace(upsert=upsert)

    monkeypatch.setattr(proc.Db, "connect", connect)
    monkeypatch.setattr(proc.Config, "load", classmethod(lambda cls: None))
    grew = []

    async def main(db):
        for wait in (asyncio.Event().wait(), asyncio.sleep(9), asyncio.to_thread(time.sleep, 0.3)):  # idle, model, tool
            before = len(beats)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wait, 0.3)
            grew.append(len(beats) - before)

    await proc._run("agent:x", main)
    assert min(grew) >= 3


async def test_a_beat_that_hangs_does_not_hold_the_next_back(monkeypatch):
    """The client waits 120 s for a silent answer, as long as the supervisor waits for a beat."""
    monkeypatch.setattr(proc, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(proc, "PROBE_TIMEOUT_SECONDS", 0.01)
    tries, written = [], asyncio.Event()

    async def upsert(table, rows):
        tries.append(rows)
        if len(tries) == 1:
            await asyncio.Event().wait()
        written.set()

    task = asyncio.create_task(proc._heartbeat(SimpleNamespace(upsert=upsert), "p"))
    async with asyncio.timeout(5):
        await written.wait()
    task.cancel()
