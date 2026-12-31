"""The supervisor: keeps every desired Clark process running, restarts a hung one and sweeps for stalled tasks
(the restart needs the process handles this process holds)."""

import asyncio
import codecs
import contextlib
import ctypes
import logging
import os
import subprocess
import time
from datetime import datetime
from typing import Any

import httpx

from clark.common.http_pool import PROBE_TIMEOUT_SECONDS
from clark.common.logs import LOG_KEEP, LOG_ROTATE_BYTES, RotatingLog, log_path
from clark.common.runtime import REPO_ROOT
from clark.common.text import printable
from clark.common.wsl import exe_cwd, resolve_exe
from clark.external import llm
from clark.kernel.db import Db
from clark.kernel.live import watch
from clark.kernel.proc import (
    HEARTBEAT_SECONDS,
    OncePerRun,
    beat_age,
    child_python,
    kill_tree,
    kill_tree_async,
    remove_agent_files,
)
from clark.supervisor import beats, processes
from clark.supervisor.disk import DiskWatch
from clark.supervisor.stack import StackWatch

log = logging.getLogger(__name__)

RESTART_DELAY_SECONDS = 1  # after any exit of a desired process, clean or not; no count ends the restarts (D-Z)
RESTART_MAX_DELAY_SECONDS = 30  # the delay doubles up to this while runs stay shorter than it; a longer run starts over
FIRST_READ_SECONDS = 2  # between tries of the first read, until the database answers
SWEEP_SECONDS = 30
# a process may take this long to its first `alive` beat (`voice` loads its models before it listens)
START_SECONDS = 600
STALL_TITLE_CHARS = 200  # a stall report quotes at most this much of the task's title


class Runner:
    def __init__(self, db: Db, local: bool, stack: StackWatch | None = None, disk: DiskWatch | None = None):
        # the local stack's watches, None in Hosted mode
        self.db, self.local, self.stack, self.disk = (
            db,
            local,
            stack,
            disk,
        )
        self.procs: dict[str, asyncio.subprocess.Process] = {}  # name -> its current OS process
        self._keepers: dict[str, tuple[list[str], asyncio.Task]] = {}
        self._began: dict[str, float] = {}  # name -> monotonic start of its current OS process
        self._stale: dict[str, float] = {}  # killed for a stale `alive` beat -> seconds from its start to its last beat
        self._agents: dict[str, dict] = {}  # process name -> the Agent's row; a deleted one's until it stops
        self._swept_at: datetime | None = None  # the last sweep, on the database's clock
        self._hung: set[str] = set()  # killed by the current sweep

    async def run(self) -> None:
        try:
            await self._apply(processes.bootstrap(self.local), stop=False)
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self._follow_agents())
                tg.create_task(self._sweeps())
                tg.create_task(self._beats())
                if self.stack and self.local:
                    tg.create_task(self.stack.run())
                if self.disk and self.local:
                    tg.create_task(self.disk.run())
        finally:
            await self._apply({}, stop=True)

    # --- processes

    async def _follow_agents(self) -> None:
        while True:  # the first read does not wait for Realtime, which joins seconds after the database answers
            try:
                await self._follow()
                break
            except Exception as e:  # noqa: BLE001 - not up yet
                log.warning("the desired processes cannot be read yet: %r", e)
                await asyncio.sleep(FIRST_READ_SECONDS)
        async for _ in watch(self.db, "agents", None):
            try:
                await self._follow()
            except Exception:  # DB down: the next wake (at least the safety read) tries again
                log.exception("reading the desired processes failed")

    async def _follow(self) -> None:
        """One full read of what should run, applied."""
        known = self._agents | await self._rows()  # before a start: an Agent may be deleted right after it
        stopped = await self._apply(await self.desired(), stop=True)
        await llm.report_missing(self.db)  # llm on a missing device runs on the CPU; Core hears once
        # A removed Agent's files and beat go once its process is gone and holds or writes them no more
        # (D-AS). `known` says which workspace it used, for as long as it runs.
        now = await self._rows()
        self._agents = {name: a for name, a in known.items() if name in self._keepers} | now
        for name in stopped:
            if name in known and name not in now:
                remove_agent_files(known[name])
                await self.db.delete("heartbeats", kind="process", id=name)
            if name in processes.FIXED:  # turned off by its setting: off is not down
                await self.db.delete("heartbeats", kind="process", id=name)
        for name, agent in now.items():
            if not agent["enabled"]:  # off is not down: no beat, also when it went off while Clark was not running
                await self.db.delete("heartbeats", kind="process", id=name)

    async def _rows(self) -> dict[str, dict]:
        return {f"agent:{a['slug']}": a for a in await self.db.select("agents")}

    async def desired(self) -> dict[str, list[str]]:
        """What should run, from the one registry in `clark.supervisor.processes`."""
        return await processes.desired(self.db, self.local)

    async def _apply(self, desired: dict[str, list[str]], stop: bool) -> list[str]:
        """Starts what is desired and, with `stop`, stops the rest. Returns the names stopped."""
        stopped = []
        for name, (argv, keeper) in list(self._keepers.items()):
            if stop and desired.get(name) != argv:
                del self._keepers[name]
                keeper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await keeper
                log.info("%s stopped", name)
                stopped.append(name)
        for name, argv in desired.items():
            if name not in self._keepers:
                self._keepers[name] = (argv, asyncio.create_task(self._keep(name, argv)))
        return stopped

    async def _keep(self, name: str, argv: list[str]) -> None:
        """Runs `argv` and starts it again after every exit, until cancelled: RESTART_DELAY_SECONDS later, twice as
        long after each further run shorter than RESTART_MAX_DELAY_SECONDS that did not end cleanly.

        A start that fails, or a nonzero exit after a run shorter than `tasks.stall_seconds`, counts one failure;
        a longer run resets the count. The run time is the one measure that fits every process (`llm` writes no
        heartbeat); that of a process killed as hung ends at its last `alive` beat. The
        count reaching `tasks.report_after_restarts` is reported once per run of failures."""
        failures, once, delay = 0, OncePerRun(), RESTART_DELAY_SECONDS
        counting: asyncio.Task | None = None

        async def count(code: int | None, ran: float) -> None:
            # A clean exit (code 0: an Agent whose row changed) neither counts nor resets. While the DB is
            # down nothing is counted: the settings read fails first.
            nonlocal failures
            try:
                if code == 0:
                    pass
                elif code is not None and ran >= await self.db.setting("tasks.stall_seconds"):
                    failures = 0
                    once.ok()
                else:
                    failures += 1
                    if not once.reported and failures >= await self.db.setting("tasks.report_after_restarts"):
                        await once.failed(lambda n=failures: self._report_crashes(name, n))
            except Exception:  # DB down: the next exit tries again; the process keeps being restarted
                log.exception("%s: counting or reporting its failures failed", name)

        try:
            _sink(name)  # this keeper owns the output handler's life: opened here, closed in the finally below
            while True:
                began, code = time.monotonic(), None  # code stays None when the start fails
                spawn = asyncio.ensure_future(_spawn(name, argv))
                try:
                    proc = await asyncio.shield(spawn)
                except asyncio.CancelledError:  # stopped while starting: the new process must not survive
                    spawn.add_done_callback(_kill_started)  # no await: a second cancel cannot skip it
                    raise
                except Exception:  # any: an error that ended this keeper would leave the process down for good
                    log.exception("%s could not start", name)
                else:
                    self.procs[name], self._began[name] = proc, time.monotonic()
                    log.info("%s started (pid %s)", name, proc.pid)
                    try:
                        code = await proc.wait()
                    finally:
                        if proc.returncode is None:  # cancelled: stop it
                            _kill_now(proc)  # before any await, so a second cancel cannot skip it
                            await proc.wait()
                    log.warning("%s exited with code %s", name, code)
                up = time.monotonic() - began
                ran = self._stale.pop(name, up)
                # Beside the restart, never before it: a database that hangs would hold the restart back, the WSL
                # keep-alive's too, which is what holds the database up. One still waiting: this exit is not counted.
                if counting is None or counting.done():
                    counting = asyncio.create_task(count(code, ran))
                if code == 0 or up >= RESTART_MAX_DELAY_SECONDS:
                    delay = RESTART_DELAY_SECONDS
                await asyncio.sleep(delay)
                delay = min(2 * delay, RESTART_MAX_DELAY_SECONDS)
        finally:
            if counting:
                counting.cancel()
            self.procs.pop(name, None)
            self._began.pop(name, None)
            _close_sink(name)

    async def _report_crashes(self, name: str, failures: int) -> None:
        body = (
            f"Process {printable(name, newlines=False)} has failed {failures} times in a row (it could not start, "
            "or exited or stopped answering soon after starting). It keeps being restarted; details are in its log."
        )
        agent = None  # a fixed process (`llm`, the WSL keep-alive) has none
        if name.startswith("agent:"):
            (agent,) = await self.db.select("agents", slug=name.removeprefix("agent:"))
        await self._tell(agent, body)

    async def _tell(self, agent: dict | None, body: str) -> None:
        """An error report from the Agent to its superior (D-R, D-GH). With no Agent, or for Core itself, a report row
        from Core to the owner: a crash-looping Core would never read an error sent to itself, and for a stalled one it
        becomes one more task that stalls and is reported in turn, each report quoting the last."""
        core = await self.db.core()
        if agent is None or agent["id"] == core["id"]:
            row = {"from_agent": core["id"], "to_agent": None, "body": body, "label": "report"}
        else:
            row = {
                "from_agent": agent["id"],
                "to_agent": await self.db.superior(agent["id"]),
                "body": body,
                "kind": "error",
            }
        await self.db.insert("messages", row)

    async def _beats(self) -> None:
        """The beats of the processes that write none themselves (`beats`)."""
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS) as http:
            checks = beats.probes(self.db, http)
            while True:
                try:
                    await beats.beat(self.db, checks, self.procs, self._keepers)
                except Exception:  # DB down: the next round tries again
                    log.exception("writing the probed heartbeats failed")
                await asyncio.sleep(HEARTBEAT_SECONDS)

    # --- stalled tasks

    async def _sweeps(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("stall sweep failed")
            await asyncio.sleep(SWEEP_SECONDS)

    async def sweep(self) -> None:
        """Restarts every hung process, reopens every task whose heartbeat stopped (`task_claim_stalled`) and handles
        each one. Not in the first sweep after a gap (the database was away, this computer slept, its clock jumped):
        no beat could be written then, and the healthy ones need the time to the next sweep to beat again."""
        stall = await self.db.setting("tasks.stall_seconds")
        report_after = await self.db.setting("tasks.report_after_restarts")
        now = datetime.fromisoformat(await self.db.rpc("db_now"))  # one read for the whole sweep
        last, self._swept_at = self._swept_at, now
        if last and (now - last).total_seconds() > 2 * SWEEP_SECONDS:
            log.info("no sweep for %.0f s; the beats are judged at the next one", (now - last).total_seconds())
            return
        try:
            await self._sweep_alive(stall, now)
        except Exception:  # the task sweep below must still run
            log.exception("liveness sweep failed")
        for task in await self.db.rpc("task_claim_stalled", p_older_than=f"{stall} seconds"):
            try:
                await self.handle_stalled(task, stall, report_after, now)
            except Exception:  # one task must not cost the others their restart or report
                log.exception("handling stalled task %s failed", task["id"])

    async def _sweep_alive(self, stall: float, now: datetime) -> None:
        """Kills a running process whose beat is older than `stall`; its keeper starts it again. For a fixed one
        (`Proc.alive`) that is the `alive` beat: its sockets hung while its heartbeat timer still ran. For an Agent it
        is the `process` beat, which comes from its event loop however long a model call or a tool takes: the loop
        hung, with or without a task. Until the first beat of this run (an older one is the previous run's) it is
        still starting, and hung only after START_SECONDS."""
        self._hung.clear()
        for name, proc in list(self.procs.items()):
            p = processes.FIXED.get(name)
            kind = "process" if name.startswith("agent:") else "alive" if p and p.alive else None
            if not kind or proc.returncode is not None:
                continue
            up = time.monotonic() - self._began.get(name, 0)
            if up < stall:
                continue
            beats = await self.db.select("heartbeats", kind=kind, id=name)
            # start to last beat; below 0: none in this run
            healthy = up - beat_age(now, beats[0]["at"]) if beats else -1
            if up - healthy <= stall or (healthy < 0 and up < START_SECONDS):
                continue
            log.warning("%s: %s beat stale; restarting it", name, kind)
            self._hung.add(name)
            self._stale[name] = healthy
            await _kill(proc)

    async def handle_stalled(self, task: dict, stall: float, report_after: int, now: datetime) -> None:
        """A task just reopened by a claim. Its Agent's process is restarted when its own heartbeat
        is stale too; otherwise the Agent's next read takes the task. The superior hears once, when restarts
        reaches `report_after`: `stall_reported` is set only after the report is written, so a failed
        write is retried at the next claim. The task keeps being retried either way."""
        agents = await self.db.select("agents", id=task["agent_id"])
        if not agents:
            return
        agent = agents[0]
        name = f"agent:{agent['slug']}"
        beats = await self.db.select("heartbeats", kind="process", id=name)
        if name not in self._hung and (not beats or beat_age(now, beats[0]["at"]) > stall):
            proc = self.procs.get(name)
            if proc and proc.returncode is None:
                log.warning("%s: heartbeat stale; restarting it for task %s", name, task["id"])
                await _kill(proc)  # its keeper starts it again
        if task["restarts"] >= report_after and not task["stall_reported"]:
            await self._report(agent, task)
            await self.db.update("tasks", {"stall_reported": True}, id=task["id"])

    async def _report(self, agent: dict, task: dict) -> None:
        title = printable(task["title"], newlines=False)
        if len(title) > STALL_TITLE_CHARS:
            title = title[:STALL_TITLE_CHARS] + "…"
        await self._tell(
            agent,
            (
                f"Task {title!r} ({task['id']}) of {printable(agent['slug'], newlines=False)} has been restarted "
                f"{task['restarts']} times after its heartbeat stopped. It keeps being retried."
            ),
        )


def single_instance(name: str = "Global\\ClarkSupervisor") -> int | None:
    """Takes the named mutex, one per PC across every logon session; None when another process
    holds it. Keep the returned handle for the life of the process: Windows releases it the moment
    the process ends, however it ends."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: a handle to the other one's mutex
        kernel32.CloseHandle(handle)
        return None
    return handle


def _kill_now(proc: asyncio.subprocess.Process) -> None:
    """The whole tree, not just the root, whose own kill is the fallback when taskkill failed."""
    kill_tree(proc.pid)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


async def _kill(proc: asyncio.subprocess.Process) -> None:
    """`_kill_now` without blocking the loop."""
    await kill_tree_async(proc.pid)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def _kill_started(spawn: asyncio.Future) -> None:
    """Kills the process a cancelled start produced, whenever that start completes."""
    if spawn.cancelled() or spawn.exception():
        return
    _kill_now(spawn.result())  # synchronous: a done-callback cannot await


async def _spawn(name: str, argv: list[str]) -> asyncio.subprocess.Process:
    if argv[0] == "wsl.exe":  # System32 wsl.exe, started from a folder WSL can translate
        argv, cwd = resolve_exe(argv), exe_cwd(argv)
    else:
        cwd = str(REPO_ROOT)
    python, launcher = child_python()
    env = {**os.environ, **(launcher if argv[0] == python else {}), **(processes.child_env(name) or {})}
    sink = _sinks[name]  # opened by `_keep`, which owns it; gone when a cancelled `_keep` closed it: no start then
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if _sinks.get(name) is not sink:  # the keeper was cancelled during the start and closed the handler: no pump
        await _kill(proc)
        raise RuntimeError(f"{name} was stopped while starting")
    # An orphan of the previous run may still hold its pipe: its pump and this one share the one handler.
    assert proc.stdout is not None  # PIPE above
    proc.pump = asyncio.create_task(_pump(proc.stdout, sink))  # pyright: ignore[reportAttributeAccessIssue] - ends at EOF
    return proc


_sinks: dict[str, logging.Handler] = {}  # process name -> its `.out` rotating handler, kept across restarts


def _sink(name: str) -> logging.Handler:
    """The one handler per process name, opened by its `_keep` before any start and closed when that `_keep` ends.
    The supervisor owns this file's rotation (the child's own `.log` is another file: two processes rotating one file
    fail on Windows, and so do two handlers). Opened now (not delayed) so the file exists from the start."""
    if name not in _sinks:
        out = log_path(name).with_suffix(".out")  # what the process prints before its own log is set up
        out.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingLog(out, maxBytes=LOG_ROTATE_BYTES, backupCount=LOG_KEEP, encoding="utf-8")
        handler.terminator, handler.formatter = "", logging.Formatter("%(message)s")
        _sinks[name] = handler
    return _sinks[name]


def _close_sink(name: str) -> None:
    if handler := _sinks.pop(name, None):
        handler.close()


async def _pump(stream: asyncio.StreamReader, handler: logging.Handler) -> None:
    """Copies the child's output into its rotating `.out` file. A failure is logged and the pipe is still drained to
    EOF: a child blocked on a full pipe would hang."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    while True:
        try:
            chunk = await stream.read(min(64 * 1024, LOG_ROTATE_BYTES))  # a read never exceeds a file's limit
        except Exception:  # a broken pipe stays broken: nothing more can be read
            log.exception("reading a child's output failed")
            return
        if not chunk:
            return
        try:
            if text := decoder.decode(chunk):
                handler.emit(logging.LogRecord("child", logging.INFO, "", 0, text, None, None))
        except Exception:  # this chunk is lost; the next ones still drain
            log.exception("writing a child's output failed")


def kill_children_on_exit() -> None:
    """Puts this process in a job object that kills every process in it when the last handle
    closes, which is when this process ends: a supervisor that dies takes its children along,
    so the one Task Scheduler starts next never runs a second copy of an Agent."""
    import win32api
    import win32job

    job: Any = win32job.CreateJobObject(None, "")  # pywin32's stubs type the handle as None/int; it is a PyHANDLE
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    # BREAKAWAY_OK: only a child that asks (CREATE_BREAKAWAY_FROM_JOB) leaves the job, which a restore started by
    # ui-api must, since its pause stops the Supervisor (ui_api/system.py).
    info["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK
    )
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    job.Detach()  # the handle is left open on purpose: it closes when this process ends
