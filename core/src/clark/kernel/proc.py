"""Entry point wrapper for Clark processes: utf-8 output, a log file and a heartbeat."""

import asyncio
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx

from clark.common.config import Config
from clark.common.http_pool import PROBE_TIMEOUT_SECONDS, scope
from clark.common.logs import LOG_KEEP, log_path, start_logging
from clark.common.runtime import DATA_ROOT
from clark.kernel.db import Db

AGENTS_DIR = DATA_ROOT / "agents"  # an Agent without a `workspace` works in AGENTS_DIR / <slug>
HEARTBEAT_SECONDS = 10

log = logging.getLogger(__name__)


def child_python() -> tuple[str, dict[str, str]]:
    """How Clark's Python children start: the base interpreter's python.exe and the environment that points it at
    the venv. A venv's python.exe is a launcher that stays as a second process above the real interpreter; started
    as the base python.exe with `__PYVENV_LAUNCHER__` set to the venv's, the interpreter resolves `sys.prefix` to the
    venv itself, so each child is one process. python.exe, never pythonw.exe: started with CREATE_NO_WINDOW it gets
    a hidden console that its own console children (claude.exe, bash) inherit; under the windowless pythonw each of
    them would open a visible window, and closing one kills that child (exit 129)."""
    base = Path(getattr(sys, "_base_executable", sys.executable)).with_name("python.exe")
    venv = Path(sys.executable).with_name("python.exe")
    return str(base), {"__PYVENV_LAUNCHER__": str(venv)}


def _taskkill() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")


def kill_tree(pid: int) -> None:
    """Kills the process and everything it started. Synchronous on purpose: callers use it where
    nothing may be awaited first (it briefly blocks the loop). A process that is already gone is not an error."""
    try:
        code = subprocess.run(
            [_taskkill(), "/T", "/F", "/PID", str(pid)],
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
    except OSError:  # callers fall back to killing the root process
        log.exception("could not run taskkill for pid %s", pid)
    else:
        if code != 0:
            log.warning("taskkill for pid %s exited with code %s", pid, code)


def kill_on_close_job(pid: int, memory_bytes: int | None = None):
    """A Windows job object around the process: what it starts later joins the job, and all of it ends when the
    job's handle is closed. With `memory_bytes`, a process's allocation past it fails (the process's, not Clark's)."""
    import win32api
    import win32con
    import win32job

    job: Any = win32job.CreateJobObject(None, "")  # pywin32's stubs type the handle as None/int; it is a PyHANDLE
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_bytes is not None:
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info["ProcessMemoryLimit"] = memory_bytes
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        handle: Any = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            handle.Close()
    except BaseException:
        job.Close()
        raise
    return job


async def kill_tree_async(pid: int) -> None:
    """kill_tree without blocking the loop."""
    await asyncio.to_thread(kill_tree, pid)


def remove_logs(name: str) -> None:
    """Deletes the process's log, its rotated logs and its .out file (D-AS: a removed Agent's). A file its running
    process still holds stays: the supervisor calls this again once it has stopped that process."""
    base = log_path(name)
    out = base.with_suffix(".out")
    rotated = [p.with_name(f"{p.name}.{i}") for p in (base, out) for i in range(1, LOG_KEEP + 1)]
    for path in (base, out, *rotated):
        try:
            path.unlink(missing_ok=True)
        except PermissionError:  # held open by the process, see above
            log.info("%s is still open; it is removed when its process stops", path.name)


def agent_workspace(agent: dict) -> str:
    """The folder the Agent works in: its `workspace` setting, else Clark's default AGENTS_DIR / <slug>."""
    return agent["workspace"] or str(AGENTS_DIR / agent["slug"])


def _left(function, path, error) -> None:
    log.info("%s is still in use (%s); it is removed when the Agent's process stops", path, type(error).__name__)


def remove_agent_files(agent: dict) -> None:
    """D-AS, for a removed Agent: its logs and, only when it worked in Clark's default folder, that folder and the
    Claude Code session folder (`<config dir>/projects/<cwd with every non-alphanumeric char as '-'>`, the SDK's own
    mapping) for it. A `workspace` the owner set anywhere else, inside the default folder included, is the owner's:
    neither it nor its sessions (possibly the owner's own) are touched. A file still in use is logged and left; the
    supervisor calls this again once it has stopped the process."""
    remove_logs(f"agent:{agent['slug']}")
    default = os.path.normcase((AGENTS_DIR / agent["slug"]).resolve())
    if os.path.dirname(default) != os.path.normcase(AGENTS_DIR.resolve()):
        return  # a slug or link leading outside data/agents/: never deleted
    used = agent_workspace(agent)
    if os.path.normcase(Path(used).resolve()) != default:
        return
    # The CLI's own project folder naming, as the installed SDK reads it (a private module: if an SDK update moves
    # it, the session folder is left and logged, the rest still goes).
    # Both spellings the CLI may have used for its cwd: as given and resolved. Each is a direct child of projects/
    # named after this Agent's own folder; a name over 200 chars carries a CLI hash and is not matched (left).
    try:
        from claude_agent_sdk._internal import sessions

        names = {sessions._get_project_dir(used), sessions._get_project_dir(sessions._canonicalize_path(used))}
    except (ImportError, AttributeError) as e:
        log.warning("the Claude Code session folder of %s is left: SDK naming unavailable (%s)", agent["slug"], e)
        names = set()
    for path in [*names, AGENTS_DIR / agent["slug"]]:
        if path.is_dir():
            shutil.rmtree(path, onexc=_left)


def run_process(name: str, main: Callable[[Db], Awaitable[None]]) -> None:
    """Runs `main` with the process's one Db (one client per process)."""
    start_logging(name)
    asyncio.run(_run(name, main))


async def _run(name: str, main: Callable[[Db], Awaitable[None]]) -> None:
    beat = None
    try:
        db = await Db.connect(Config.load(), name if name.startswith("agent:") else "system")
        beat = asyncio.create_task(_heartbeat(db, name))
        log.info("%s started", name)
        async with scope():
            await main(db)
    finally:
        if beat:
            beat.cancel()
        log.info("%s stopped", name)


_alive_due: set[str] = set()  # processes whose work path reported since their last alive beat


async def _heartbeat(db: Db, name: str) -> None:
    """The process beat, and in the same upsert the alive beat when the work path marked it due."""
    while True:
        due = name in _alive_due
        _alive_due.discard(name)  # before the write: a mark that lands during it is the next beat's, never dropped
        try:
            rows = [{"kind": "process", "id": name, "at": "now"}]
            if due:
                rows.append({"kind": "alive", "id": name, "at": "now"})
            # one request that hangs must not hold the next beats back: the supervisor would kill a healthy process
            await asyncio.wait_for(db.upsert("heartbeats", rows), PROBE_TIMEOUT_SECONDS)
        except Exception:  # any failure: a missed beat must not stop the heartbeat
            if due:
                _alive_due.add(name)  # tried again
            log.exception("heartbeat failed")
        await asyncio.sleep(HEARTBEAT_SECONDS)


def alive(name: str) -> None:
    """The `alive` beat of a process with sockets (`Proc.alive`): marks it due; the heartbeat writes it within
    HEARTBEAT_SECONDS. Call it from the work path, never from a timer: a hung socket must stop the beat so the
    supervisor restarts the process."""
    _alive_due.add(name)


def beat_age(now: datetime, at: str) -> float:
    """Seconds from a heartbeat's `at` to `now`, the database's clock read once per sweep (heartbeats are written as
    its now()); the WSL VM's clock can drift from Windows', after sleep in particular."""
    return (now - datetime.fromisoformat(at)).total_seconds()


class OncePerRun:
    """One report per run of failures (D-R). `failed(send)` awaits `send()` for the run's first failure only; a send
    that raises leaves the run unreported, so the next failure sends again. `ok()` ends the run."""

    def __init__(self):
        self.reported = False

    async def failed(self, send: Callable[[], Awaitable[object]]) -> None:
        if not self.reported:
            await send()
            self.reported = True  # after the send: a lost one is tried again

    def ok(self) -> None:
        self.reported = False


async def core_error(db: Db, body: str) -> None:
    """An error from Core to itself (D-R): for a process with no Agent of its own. Skipped while the same error still
    waits (untaken, or its task not closed): a process that restarts loses its OncePerRun, and each restart would
    otherwise open one more Core task for one problem."""
    core = await db.core()
    same = await db.select(
        "messages",
        order="created_at",
        columns="id",
        body=body,
        kind="error",
        from_agent=core["id"],
        to_agent=core["id"],
    )
    if same:
        tasks = await db.select("tasks", columns="state", origin_message_id=same[-1]["id"])
        if not tasks or tasks[0]["state"] not in ("done", "failed"):
            return
    await db.insert("messages", {"from_agent": core["id"], "to_agent": core["id"], "body": body, "kind": "error"})


async def self_probe(
    name: str,
    urls: list[str],
    *,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Awaitable] = asyncio.sleep,
) -> None:
    """The `alive` beat comes from the work path: each heartbeat period every listener of the process has to answer
    its own `/alive` request before `name` beats. `client` and `sleep` are for tests; the client is closed here."""
    async with client or httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS) as http:
        while True:
            try:
                if all([(await http.get(url)).status_code == HTTPStatus.OK for url in urls]):
                    alive(name)
            except Exception as e:  # noqa: BLE001 - no beat this round; the supervisor acts on a lasting silence
                log.warning("self-probe failed: %r", e)
            await sleep(HEARTBEAT_SECONDS)
