"""The system state in one read (D-EO): Home shows it, Core's `system_status` tool returns it, and each Core
run starts with its attention line when something needs attention."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime

from clark.common.text import printable
from clark.kernel import voice_gate
from clark.kernel.db import Db
from clark.kernel.proc import beat_age
from clark.kernel.rows import Row

UNFINISHED = ["open", "running", "waiting"]
UP_SECONDS = 60  # a process whose last beat is younger is up
DISK_SLOW_SECONDS = 3600  # the disk needs attention this long after its last slow write (supervisor/disk.py)


def up(at: str | None, now: datetime) -> bool:
    """Whether a process that beat last at `at` is up, on the database's clock: the one rule for every screen."""
    return at is not None and beat_age(now, at) < UP_SECONDS


async def core_state(db: Db) -> dict:
    """What Core does now. `stopped` (the emergency stop) wins over `down` (no fresh heartbeat). `working`: it has a
    running task; `answering`: one of those came from a message of the owner's; `tool`: the tool that one runs now,
    the last begun, or None."""
    core = await db.core()
    beats, system, running, now = await asyncio.gather(
        db.select("heartbeats", kind="process", id=f"agent:{core['slug']}"),
        db.select("system_state", id=1),
        db.select("tasks", agent_id=core["id"], state="running"),
        db.rpc("db_now"),
    )
    alive = up(beats[0]["at"] if beats else None, datetime.fromisoformat(now))
    state = "stopped" if system[0]["emergency_stop"] else "up" if alive else "down"
    origins = [t["origin_message_id"] for t in running if t["origin_message_id"]]
    asked = await db.select("messages", in_={"id": origins}, is_null=("from_agent",), columns="id")
    ids = {m["id"] for m in asked}
    calls = await db.select(
        "tool_calls",
        columns="id,tool,started_at",
        order="started_at",
        is_null=("finished_at",),
        in_={"task_id": [t["id"] for t in running if t["origin_message_id"] in ids]},
    )
    on = state == "up"  # a dead Core's task still says running
    return {
        "state": state,
        "working": on and bool(running),
        "answering": on and bool(asked),
        "tool": calls[-1]["tool"] if on and calls else None,
    }


def stalled(task: Row, now: datetime, stall_seconds: float) -> bool:
    """A running task whose heartbeat is older than `tasks.stall_seconds`; `now` is the database's clock."""
    return task["state"] == "running" and beat_age(now, task["heartbeat_at"]) > stall_seconds


@dataclass(frozen=True)
class Status:
    now: datetime  # the database's clock: every age is measured on it
    emergency_stop: bool
    last_backup: str | None
    processes: list[tuple[str, str | None]]  # (name, last heartbeat or None)
    agents: dict[str, str]  # id -> slug
    tasks: list[dict]  # open, running and waiting, oldest first
    approvals: list[dict]  # pending, oldest first
    failing: list[dict]  # events in state `failing`
    core_errors: list[dict]  # error reports no Agent has taken in (_errors)
    devices: list[dict]
    stall_seconds: float
    disk_slow: str | None = None  # the last write the database's drive took seconds for

    def only(self, agent_ids: set[str]) -> "Status":
        """The same moment, narrowed to these Agents: what a manager sees of its own team (D-GH). The devices stay."""
        names = {f"agent:{self.agents[i]}" for i in agent_ids if i in self.agents}
        return replace(
            self,
            processes=[p for p in self.processes if p[0] in names],
            **{
                f: [r for r in getattr(self, f) if r["agent_id"] in agent_ids]
                for f in ("tasks", "approvals", "failing")
            },
            core_errors=[m for m in self.core_errors if m["to_agent"] in agent_ids],
        )

    def age(self, at: str) -> int:
        return int((self.now - datetime.fromisoformat(at)).total_seconds())

    def stalled(self) -> list[dict]:
        return [t for t in self.tasks if stalled(t, self.now, self.stall_seconds)]

    def attention(self) -> str | None:
        """One line for Core, or None when nothing needs attention."""
        counts = (
            (len(self.approvals), "approval", "waiting"),
            (len(self.stalled()), "task", "stalled"),
            (len(self.failing), "event", "failing"),
            (len(self.core_errors), "error report", "not read"),
        )
        parts = [f"{n} {noun}{'' if n == 1 else 's'} {what}" for n, noun, what in counts if n]
        if self.disk_slow and self.age(self.disk_slow) < DISK_SLOW_SECONDS:
            parts.append("the database's disk is slow")
        if not parts and not self.emergency_stop:
            return None
        return "System: " + ", ".join([*parts, f"emergency stop {'on' if self.emergency_stop else 'off'}"]) + "."


async def _errors(db: Db) -> list[dict]:
    """`error` messages that no task has taken in and that are older than `tasks.stall_seconds`, oldest first, whoever
    they are for: a superior that does not work must not hide them (D-GH)."""
    return await db.rpc_rows("errors_waiting", p_seconds=await db.setting("tasks.stall_seconds"))


async def snapshot(db: Db, expected: Iterable[str] = ()) -> Status:
    """Every read at once. `expected`: process names listed even before their first heartbeat."""
    (
        state,
        backup,
        beats,
        agents,
        tasks,
        approvals,
        failing,
        core_errors,
        devices,
        now,
        stall,
        disk,
    ) = await asyncio.gather(
        db.select("system_state", id=1),
        db.select("heartbeats", kind="backup", id="last"),
        db.select("heartbeats", order="id", kind="process"),
        db.select("agents", order="slug"),
        db.select("tasks", order="created_at", in_={"state": UNFINISHED}),
        db.select("approvals", order="created_at", state="pending"),
        db.select("events", order="created_at", state="failing"),
        _errors(db),
        db.select("devices", order="created_at"),
        db.rpc("db_now"),
        db.setting("tasks.stall_seconds"),
        db.select("heartbeats", kind="disk", id="slow"),
    )
    beat = {b["id"]: b["at"] for b in beats}
    return Status(
        now=datetime.fromisoformat(now),
        emergency_stop=state[0]["emergency_stop"],
        last_backup=backup[0]["at"] if backup else None,
        processes=[(name, beat.get(name)) for name in dict.fromkeys([*expected, *beat])],
        agents={a["id"]: a["slug"] for a in agents},
        tasks=tasks,
        approvals=approvals,
        failing=failing,
        core_errors=core_errors,
        devices=devices,
        stall_seconds=stall,
        disk_slow=disk[0]["at"] if disk else None,
    )


def _shown(value) -> str:
    return printable(str(value), newlines=False)


def _since(seconds: int) -> str:
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= 2 * size:
            return f"{seconds // size} {unit}s"
    return f"{seconds} seconds"


def task_line(task: Row, slug: str, now: datetime) -> str:
    """One task: id, Agent, state, age, last beat, restarts, title (Home, the Agents page, Core's tools)."""
    age = int((now - datetime.fromisoformat(task["created_at"])).total_seconds())
    beat = int((now - datetime.fromisoformat(task["heartbeat_at"])).total_seconds())
    return (
        f"{task['id']}  {_shown(slug)}  {task['state']}  age {age}s  beat {beat}s ago  "
        f"restarts {task['restarts']}  {_shown(task['title'])}"
    )


def render(s: Status) -> str:
    """The snapshot as text, for `system_status`."""

    def slug(agent_id: str) -> str:
        return s.agents.get(agent_id, agent_id)

    width = max((len(_shown(name)) for name, _ in s.processes), default=0)
    lines = [
        f"Emergency stop: {'on' if s.emergency_stop else 'off'}",
        f"Last backup: {_since(s.age(s.last_backup)) + ' ago' if s.last_backup else 'never'}",
        f"Last slow disk write: {_since(s.age(s.disk_slow)) + ' ago' if s.disk_slow else 'never'}",
        "",
        "Processes (last heartbeat):",
        *(f"  {_shown(name):<{width}}  {f'{s.age(at)}s ago' if at else '-'}" for name, at in s.processes),
        "",
        f"Unfinished tasks: {len(s.tasks)}",
        *(f"  {task_line(t, slug(t['agent_id']), s.now)}" for t in s.tasks),
        "",
        f"Pending approvals: {len(s.approvals)}",
        *(f"  {a['id']}  {_shown(slug(a['agent_id']))}  {_shown(a['summary'])}" for a in s.approvals),
        "",
        f"Failing events: {len(s.failing)}",
        *(
            f"  {e['id']}  {_shown(slug(e['agent_id']))}  {_shown(e['source'])}  attempts {e['attempts']}  "
            f"{_shown(e['last_error'] or '-')}"
            for e in s.failing
        ),
        "",
        f"Error reports not read yet: {len(s.core_errors)}",
        *(f"  for {_shown(slug(m['to_agent']))}: {_shown(m['body'])}" for m in s.core_errors),
        "",
        f"Devices: {len(s.devices)}",
        *(
            f"  {_shown(d['name'])}  {d['platform']}  {'connected' if voice_gate.connected(d) else 'offline'}"
            for d in s.devices
        ),
    ]
    return "\n".join(lines)
