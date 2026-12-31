"""The periodic work of `system` that needs no process handle: the device session and event backlog sweeps, the
daily backup timer, and retention. The task stall sweep stays in the supervisor: it restarts Agent processes."""

import asyncio
import contextlib
import logging
import os
import subprocess
import time
from datetime import datetime, timedelta

from clark.common.runtime import REPO_ROOT
from clark.common.text import printable
from clark.documents.cache import prune_ingest
from clark.kernel.db import Db
from clark.kernel.proc import OncePerRun, beat_age, child_python, core_error, kill_tree

log = logging.getLogger(__name__)

SWEEP_SECONDS = 30
EVENT_BACKLOG_REPORT = 50  # new events one Agent may have untaken before its superior hears of it, once per backlog
PHONE_NOTIFICATION_DAYS = 3  # how long a phone's notification is kept (D-DJ)
BACKUP_POLL_SECONDS = 30  # how often the backup timer reads the wall clock and `backup.at`
MAINTENANCE_SECONDS = 3600  # how often retention runs
HISTORY_PRUNE_SECONDS = 24 * 3600  # old history rows are deleted once a day (the periods are in history_prune())


# --- sweeps


async def sweeps(db: Db) -> None:
    while True:
        try:
            stall = await db.setting("tasks.stall_seconds")
            now = datetime.fromisoformat(await db.rpc("db_now"))  # one read for the whole sweep
            try:
                await sweep_devices(db, stall, now)
            except Exception:  # the backlog sweep below must still run
                log.exception("device session sweep failed")
            await sweep_backlogs(db)
        except Exception:
            log.exception("sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)


async def sweep_backlogs(db: Db) -> None:
    """An Agent with over `EVENT_BACKLOG_REPORT` untaken events tells its superior once (the database flags the
    newest)."""
    rows = await db.rpc("event_backlogs", p_over=EVENT_BACKLOG_REPORT)
    if not rows:
        return
    slugs = {a["id"]: a["slug"] for a in await db.select("agents", in_={"id": [r["agent_id"] for r in rows]})}
    for row in rows:
        body = (
            f"Agent {printable(slugs.get(row['agent_id'], '?'), newlines=False)} has {row['untaken']} events "
            "no task has taken yet; they wait until it runs."
        )
        to = await db.superior(row["agent_id"])
        await db.insert("messages", {"from_agent": row["agent_id"], "to_agent": to, "body": body, "kind": "error"})


async def sweep_devices(db: Db, stall: float, now: datetime) -> None:
    """Closes `abandoned` every open `device_sessions` row whose Agent's process heartbeat is older than `stall`
    (or missing): its controller died and did not come back."""
    rows = await db.select("device_sessions", is_null=("ended_at",))
    agents = {a["id"]: a["slug"] for a in await db.select("agents", in_={"id": [r["agent_id"] for r in rows]})}
    for agent_id in {r["agent_id"] for r in rows}:
        beats = await db.select("heartbeats", kind="process", id=f"agent:{agents.get(agent_id)}")
        if not beats or beat_age(now, beats[0]["at"]) > stall:
            await db.update(
                "device_sessions", {"ended_at": "now", "outcome": "abandoned"}, is_null=("ended_at",), agent_id=agent_id
            )


# --- the daily backup


async def backups(db: Db, clock=datetime.now, sleep=asyncio.sleep) -> None:
    """At each `backup.at` (local time) runs `python -m clark.backup` and waits for it. The wall clock is read every
    BACKUP_POLL_SECONDS: a PC that slept through the time backs up when it wakes, and a changed setting counts at
    once. A bad `backup.at` is reported like a failed run. A start that finds no backup in the last 24 h backs up
    at the first poll (a night the process missed is made up)."""
    once, setting_once, plan = OncePerRun(), OncePerRun(), None  # plan: (the setting's value, the next run)
    caught_up = False
    while True:
        try:
            at = await db.setting("backup.at")
            if not caught_up:
                last = await db.select("heartbeats", kind="backup", id="last")
                now = datetime.fromisoformat(await db.rpc("db_now"))
                caught_up = True
                if not last or beat_age(now, last[0]["at"]) > 24 * 3600:
                    plan = (at, clock())
            if plan is None or plan[0] != at:
                try:
                    plan = (at, next_backup(clock(), at))
                    setting_once.ok()
                except (ValueError, TypeError):
                    body = f'Setting backup.at is {at!r}; it must be a local time like "04:00". No backup runs until it is fixed.'
                    await setting_once.failed(lambda body=body: core_error(db, body))
            if plan and clock() >= plan[1]:
                plan = None
                await backup(db, once)
                continue
        except Exception:  # DB down or the report failed: the next poll tries again
            log.exception("the backup timer failed")
        await sleep(BACKUP_POLL_SECONDS)


async def backup(db: Db, once: OncePerRun) -> None:
    code = await _run_backup()
    if code == 0:
        once.ok()
        return
    body = (
        "The daily backup failed. Nothing was deleted; the older backups are kept. Details are in "
        "data\\logs\\backup.log. It is tried again at the next backup.at."
    )
    await once.failed(lambda: core_error(db, body))


def next_backup(now: datetime, at: str) -> datetime:
    """The first local `at` ("HH:MM") after `now`; ValueError for anything else."""
    wanted = datetime.strptime(at, "%H:%M")
    run = now.replace(hour=wanted.hour, minute=wanted.minute, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


async def _run_backup() -> int:
    """`python -m clark.backup` to its end; its exit code (1 when it could not start). Stopped with `system`."""
    try:
        python, launcher = child_python()
        proc = await asyncio.create_subprocess_exec(
            python,
            "-m",
            "clark.backup",
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            env={**os.environ, **launcher},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        log.exception("the backup process could not start")
        return 1
    try:
        return await proc.wait()
    finally:
        if proc.returncode is None:  # cancelled: stop it
            kill_tree(proc.pid)
            with contextlib.suppress(ProcessLookupError):
                proc.kill()


# --- retention: independent of backup duration, schedule and success


async def maintenance(db: Db, clock=time.monotonic, sleep=asyncio.sleep) -> None:
    """Every MAINTENANCE_SECONDS: phone notifications and parse leftovers; once a day, old history rows."""
    history_due = clock()
    while True:
        try:
            await db.rpc("phone_notifications_prune", p_days=PHONE_NOTIFICATION_DAYS)
        except Exception:
            log.exception("pruning phone notifications failed")
        if clock() >= history_due:
            try:
                log.info("history pruned: %s", await db.rpc("history_prune"))
                history_due = clock() + HISTORY_PRUNE_SECONDS
            except Exception:  # tried again at the next pass
                log.exception("pruning old history failed")
        await asyncio.to_thread(prune_ingest)
        await sleep(MAINTENANCE_SECONDS)
