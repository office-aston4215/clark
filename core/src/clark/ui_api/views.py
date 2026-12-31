"""The views an app can watch: the tables whose changes read the view again, and its read. A view is sent
again only when its data changed, as a patch where that is smaller (`server._shorter`). `ui-api` watches
every table named here from its start to its end (`server.Api`), so a view added here needs no other wiring."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from clark.common.config import Config
from clark.kernel import live, voice_gate
from clark.kernel.db import Db
from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.kernel.status import Status, snapshot, up
from clark.supervisor import processes


@dataclass(frozen=True)
class ViewSpec:
    tables: tuple[str, ...]  # a change in one of them reads the view again, for the apps watching it
    read: Callable[[Db, dict], Awaitable[dict]]
    every: float | None = None  # seconds: while watched, the view is also read again this often
    # The feed: `read` gives {"items": [...], "state": {...}, "whole": the items are all there are}; a watch
    # sends `ui.Feed` with only the items whose data changed, the ids that are gone, and the state when it changed. An
    # app that takes patches gets this data as any other view's.
    incremental: bool = False


def status_data(s: Status) -> dict:
    """What every page reads of the system state: the stop, the open tasks, the waiting approvals, the processes,
    the last backup and the error reports not read yet."""
    stalled = {t["id"] for t in s.stalled()}

    def slug(agent_id: str) -> str:
        return s.agents.get(agent_id, agent_id)

    return {
        "now": s.now.isoformat(),  # the clock of every `at` here
        "emergency_stop": s.emergency_stop,
        "last_backup": s.last_backup,
        "processes": [{"name": name, "at": at, "up": up(at, s.now)} for name, at in s.processes],
        "tasks": [
            {"id": t["id"], "agent": slug(t["agent_id"]), "state": t["state"], "stalled": t["id"] in stalled}
            for t in s.tasks
        ],
        "approvals": [{"id": a["id"], "agent": slug(a["agent_id"]), "summary": a["summary"]} for a in s.approvals],
        "core_errors": [
            (m.get("body") or "").strip().split("\n")[0][:120] for m in s.core_errors
        ],  # the waiting card names them
    }


async def _status(db: Db, args: dict) -> dict:
    async def shown() -> Status:
        return await snapshot(db, ["supervisor", *await processes.names(db, Config.load().mode == "local")])

    now, (ok, why) = await asyncio.gather(shown(), voice_gate.eligible(db, datetime.now(UTC)))
    return status_data(now) | {"voice_gate": {"eligible": ok, "why": why}, "realtime": live.joined(db)}


VIEWS: dict[str, ViewSpec] = {
    # `heartbeats` is not among its tables: every process writes one each HEARTBEAT_SECONDS, so the process list
    # is read on that interval instead, and at once when another of its tables changes. `devices`: the voice gate.
    "status": ViewSpec(("tasks", "approvals", "devices", "system_state"), _status, HEARTBEAT_SECONDS),
}
