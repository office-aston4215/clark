"""The monitor trigger: the receiving Agent's executor calls an MCP tool every `spec.every` seconds (it already holds
the MCP sessions; `system` holds none). The first result after a creation or enable is the baseline;
a result whose hash differs from the stored one is an event. Read-only is not required, but a call of a tool that is
not read-only is audited (ruling 5)."""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime

from clark.agent.mcp_client import McpServers
from clark.common.text import fenced, printable
from clark.kernel.audit import audit
from clark.kernel.live import watch
from clark.kernel.permissions import allowed_mcp, approval_required
from clark.trigger import events

log = logging.getLogger(__name__)

PROBLEM = "Monitor "  # the start of every problem text written here


def _refusal(agent: dict, spec: dict) -> str | None:
    """Ruling 5, against the Agent row as it is now."""
    server, tool = spec["server"], spec["tool"]
    if server not in allowed_mcp(agent):
        return f"{PROBLEM}server {server} is not in permissions.mcp; no call is made until it is added back."
    if f"mcp.{server}.{tool}" in approval_required(agent):
        return f"{PROBLEM}tool mcp.{server}.{tool} is in permissions.approval; no call is made until it is removed."
    return None


def _wait(row: dict) -> float:
    """Seconds until the next call: none when no call was ever made."""
    called = row["cursor"].get("called_at")
    if not called:
        return 0
    due = datetime.fromisoformat(called).timestamp() + row["spec"]["every"]
    return max(0.0, due - datetime.now(UTC).timestamp())


async def _check(db, mcp: McpServers, row: dict) -> bool:
    """One call (or one refusal) for the row. False when the row is gone or disabled."""
    spec = row["spec"]
    server, tool = spec["server"], spec["tool"]
    agents = await db.select("agents", id=row["agent_id"])
    if not agents:
        return False
    if refused := _refusal(agents[0], spec):
        await events.report(db, [row], PROBLEM, refused)
        await events.store_cursor(db, row, called_at=datetime.now(UTC).isoformat())
        return True
    if not mcp.read_only(server, tool):
        await audit(db, "monitor.call", f"mcp.{server}.{tool}", {"trigger": row["id"]})
    result = await mcp.call(server, tool, spec["args"])
    called_at = datetime.now(UTC).isoformat()
    if result is None:  # the owner's change of the server: nothing to report, the next call decides
        await events.store_cursor(db, row, called_at=called_at)
        return True
    text, failed = result
    if failed:
        await events.report(
            db,
            [row],
            PROBLEM,
            f"{PROBLEM}call mcp.{server}.{tool} failed:\n{fenced(f'mcp.{server}', printable(text)[:300])}",
        )
        await events.store_cursor(db, row, called_at=called_at)  # the hash is kept
        return True
    await events.clear(db, [row], PROBLEM)
    digest = hashlib.sha256(text.encode()).hexdigest()
    old = row["cursor"].get("sha256")
    if old is not None and old != digest:
        event = await events.emit(
            db,
            row,
            dedup=f"{digest}:{called_at}",
            payload={"server": server, "tool": tool},
            body=f"Monitor {row['id']}: mcp.{server}.{tool} changed\n{fenced(f'mcp.{server}', text)}",
        )
        if event is None:
            if not await db.select("triggers", id=row["id"], enabled=True):
                return False  # gone or disabled
            await events.store_cursor(db, row, called_at=called_at)  # a duplicate: wait `every`, call again later
            return True
    await events.store_cursor(db, row, sha256=digest, called_at=called_at)  # old is None: the baseline, no event
    return True


async def _follow(db, mcp: McpServers, trigger_id: str) -> None:
    while rows := await db.select("triggers", id=trigger_id, enabled=True):
        row = rows[0]
        if wait := _wait(row):
            await asyncio.sleep(wait)
            continue  # read the row again: it may have been reset or disabled meanwhile
        try:
            if not await _check(db, mcp, row):
                return
        except Exception:  # DB down: the next round tries again
            log.exception("monitor %s failed", trigger_id)
            await asyncio.sleep(row["spec"]["every"])


async def monitoring(db, agent_row: dict, mcp: McpServers) -> None:
    """One task per enabled monitor row of this Agent. A task is restarted only when its row's spec changes (its own
    cursor writes and the 30 s safety read must not); a row that appears or goes away starts or stops one."""
    tasks: dict[str, asyncio.Task] = {}
    specs: dict[str, dict] = {}

    try:
        async for _ in watch(db, "triggers", f"agent_id=eq.{agent_row['id']}"):
            try:
                found = await db.select("triggers", kind="monitor", enabled=True, agent_id=agent_row["id"])
            except Exception:  # DB down: the next wake tries again
                log.exception("reading the monitor triggers failed")
                continue
            current = {r["id"]: r["spec"] for r in found}
            await events.reconcile(tasks, specs, current, lambda i: _follow(db, mcp, i))
            specs = current
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
