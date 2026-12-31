"""Pauses Clark while a restore (`restore.py`) replaces its database.

The Supervisor's scheduled task is disabled (so nothing starts it again), every Clark Python process is stopped, and a
WSL keep-alive holds the distro up, because the Supervisor's own keep-alive goes with it. Resuming enables and starts
the task again, whatever happened in between but `StayPaused`.
"""

import asyncio
import logging
import os
import subprocess
from contextlib import asynccontextmanager
from datetime import datetime

from clark.common.wsl import DISTRO, exe_cwd, resolve_exe
from clark.kernel.db import Db
from clark.kernel.proc import HEARTBEAT_SECONDS, beat_age, kill_tree

log = logging.getLogger(__name__)

TASK = "Clark Supervisor"
STALE_SECONDS = 3 * HEARTBEAT_SECONDS  # a heartbeat this old: the Supervisor is gone
POLL_SECONDS = 2
POLLS = 60  # 2 minutes of a Supervisor that keeps beating: something still runs it, nothing is paused

_sleep = asyncio.sleep  # tests replace it


class PauseError(Exception):
    pass


class StayPaused(Exception):
    """Raised inside `paused`: Clark must not run on what is there now, so nothing is resumed."""


async def _ps(script: str) -> None:
    argv = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "$ErrorActionPreference = 'Stop'; " + script,
    ]
    done = await asyncio.to_thread(
        subprocess.run,
        resolve_exe(argv),
        check=False,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if done.returncode != 0:
        raise PauseError(
            f"PowerShell failed ({script.split()[0]}): {done.stderr.decode('utf-8', 'replace').strip()[:300]}"
        )


def _keepalive_start() -> subprocess.Popen | None:
    argv = ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", "/bin/sleep", "infinity"]
    try:
        return subprocess.Popen(
            resolve_exe(argv),
            cwd=exe_cwd(argv),
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:  # no WSL here (Hosted): nothing to hold up
        return None


def _keepalive_stop(keep: subprocess.Popen | None) -> None:
    if keep is not None:
        kill_tree(keep.pid)


def _others() -> str:
    """Every Clark Python process but the one that pauses (a restore, or setup's change of the database secret): a
    venv's python.exe stays above the interpreter as a launcher with the same command line, and stopping it ends the
    interpreter too."""
    return (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match '-m\\s+clark\\.' "
        "-and $_.CommandLine -notmatch '-m\\s+clark\\.(backup\\s+restore|setup\\s+own-secret)' "
        f"-and $_.ProcessId -ne {os.getpid()} }}"
    )


def _stop_clark_script() -> str:
    return _others() + " | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"


async def _wait_for_silence(db: Db) -> None:
    """Until the Supervisor's heartbeat is older than STALE_SECONDS on the database's clock, or the database does not
    answer (nothing writes then)."""
    for _ in range(POLLS):
        try:
            rows = await db.select("heartbeats", kind="process", id="supervisor")
            if not rows:
                return
            if beat_age(datetime.fromisoformat(await db.rpc("db_now")), rows[0]["at"]) > STALE_SECONDS:
                return
        except Exception:  # noqa: BLE001 - the stack does not answer: nothing is writing
            return
        await _sleep(POLL_SECONDS)
    raise PauseError("The Supervisor's heartbeat is still fresh after its processes were stopped; not pausing.")


async def _resume(keep: subprocess.Popen | None) -> None:
    failed = []
    for script in (f"Enable-ScheduledTask -TaskName '{TASK}' | Out-Null", f"Start-ScheduledTask -TaskName '{TASK}'"):
        try:
            await _ps(script)
        except Exception:
            log.exception("resuming Clark failed")
            failed.append(script.split()[0])
    _keepalive_stop(keep)
    if failed:
        raise PauseError(f"Clark may stay paused: {', '.join(failed)} failed. Run them in PowerShell (task '{TASK}').")


@asynccontextmanager
async def paused(db: Db):
    keep, stay = _keepalive_start(), False
    try:
        await _ps(f"Disable-ScheduledTask -TaskName '{TASK}' | Out-Null")
        await _ps(_stop_clark_script())
        await _wait_for_silence(db)
        yield
    except StayPaused:
        stay = True
        raise
    finally:
        # A cancel arriving while the task is resumed must not skip Enable or Start: the resume runs as its own task,
        # and a cancel of this one only waits for it (and is raised after).
        resume = asyncio.ensure_future(asyncio.to_thread(_keepalive_stop, keep) if stay else _resume(keep))
        cancelled = False
        while not resume.done():
            try:
                await asyncio.shield(resume)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:  # noqa: BLE001 - its own error is raised by `result()` below
                break
        resume.result()
        if cancelled:
            raise asyncio.CancelledError
