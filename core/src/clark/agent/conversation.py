"""Conversation tool context and provider event bookkeeping, independent of scheduling."""

import asyncio
import hashlib
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from postgrest.exceptions import APIError

from clark.agent import approvals
from clark.agent.ledger import LeaseLost
from clark.agent.mcp_client import McpServers
from clark.agent.run.inputs import device_late
from clark.agent.run.state import NO_REPLY, RunState, require_run
from clark.common.text import printable
from clark.kernel.db import Db
from clark.kernel.execution import current_invocation
from clark.kernel.tool_result import ToolResult, failure
from clark.providers.base import ChainSession, Metered, ModelChain, Usage

if TYPE_CHECKING:
    from clark.agent.run.task_run import TaskRuns

log = logging.getLogger(__name__)

TELL_MANAGER_REFUSED = (
    "Not sent: this task was started by a request, so its result is sent automatically when it closes "
    "(to the requester, or as an error report when that is not possible); tell_manager is for tasks with no "
    "automatic result."
)


class ConversationContext:
    """A chain session and its tools; the ToolContext and ToolEvents of the run in progress.

    claude_sdk binds the tools when its session starts, so Core's one conversation outlives its runs and
    routes every call to the current one.
    """

    def __init__(self, ex: "TaskRuns", chain: ChainSession):
        self.ex, self.chain = ex, chain
        self.tools = ex.tool_factory(self)
        self._mcp_seen = ex.mcp.version if ex.mcp else -1
        self.work: RunState | None = None
        self.run = ""  # the id of the current run, or the last one: what the log lines name (`logs.RUN`)
        self.calls: dict[str, tuple[str, str, str]] = {}  # provider call id -> (ledger call id, session id, run)
        # canonical args -> provider call ids of started `device_task` calls whose handler has not taken them yet;
        # matched by args, since the claude_sdk provider reports a start outside the handler's own task
        self._device_calls: dict[str, list[str]] = {}
        self.live: set[str] = set()  # provider call ids running in the current turn (they keep the beats going)
        self._starting = asyncio.Lock()  # tools may start at once: each start, and the text before it, is told whole
        self.waiting = False  # a limit-reset wait between turns: the run is alive, not hung

    def busy(self) -> bool:
        return bool(self.live) or self.waiting

    @property
    def mcp(self) -> McpServers | None:
        return self.ex.mcp

    def sync_tools(self) -> None:
        """Takes the MCP tool lists as they are now (a server started late, or said its tools changed), in place: the
        approval path and the providers hold this list."""
        if self.ex.mcp and self.ex.mcp.version != self._mcp_seen:
            self._mcp_seen = self.ex.mcp.version
            self.tools[:] = self.ex.tool_factory(self)

    # ToolContext

    async def send_message(self, to: str, body: str) -> ToolResult:
        return await self.ex.send(to, body, self.work.thread if self.work else None)

    async def tell_manager(self, body: str) -> ToolResult:
        """D-X, D-AD, D-GH: a notice to this Agent's superior, from any run whose tasks get no automatic result."""
        if any(o["kind"] not in NO_REPLY for o in require_run(self.work).origins):
            return failure(TELL_MANAGER_REFUSED, "not_applicable", effect_state="none")
        row = {
            "from_agent": self.ex.id,
            "to_agent": await self.ex.db.superior(self.ex.id),
            "body": body,
            "kind": "notice",
        }
        sent = await self.ex.db.insert("messages", row)
        return ToolResult(f"Sent as notice {sent['id']}.", effect_state="completed")

    # For the device tools (`device_tools`)

    @property
    def db(self) -> Db:
        return self.ex.db

    @property
    def model_chain(self) -> ModelChain:
        return self.ex.chain

    def task_id(self) -> str:
        if invocation := current_invocation():
            return invocation.task_id
        work = require_run(self.work)
        return (work.turn or work.tasks[0])["id"]

    def session_id(self) -> str:
        return require_run(self.work).session

    def owner_messages(self, new: bool = False) -> list[dict]:
        """The owner's messages (`from_agent` null) among the origins of the current run, oldest first: `messages`
        rows with `id`, `spoken`, `created_at`; none outside a run. `new`: only those this run added to the transcript,
        not an old parent task's origin it re-included. The evidence for `memory_confirm` (D-ER)."""
        if self.work is None:
            return []
        owner = (
            o for o in self.work.origins if o["from_agent"] is None and (not new or o["id"] in self.work.added_origins)
        )
        return sorted(owner, key=lambda o: (datetime.fromisoformat(o["created_at"]), o["id"]))

    async def device_run(self, coro, args: dict) -> ToolResult:
        """`device_task`'s work in its own asyncio task: a cancelled turn (Core's voice cut-in, an owner interrupt)
        does not reach it; it ends by itself (done, take-back, the emergency stop, a device drop). When the turn was
        cancelled, the call's result has no place left: the job's end finishes the call and notes its result."""
        waiting = self._device_calls.get(_canon(args)) or []
        call_id = waiting.pop(0) if waiting else None
        call = (call_id, *self.calls[call_id]) if call_id in self.calls else None
        job = self.ex.device_job(coro)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            if call:
                job.add_done_callback(lambda j: self.ex.device_job(device_late(self.ex.ledger, j, *call)))
            raise

    async def task_split(self, title: str, body: str, agent: str) -> ToolResult:
        """A subtask for `agent` (empty: this Agent). Its close wakes this task, which waits for it."""
        rows = await self.ex.db.select("agents", slug=agent) if agent else [{"id": self.ex.id}]
        if not rows:
            return failure(f"Not created: there is no agent {agent!r}.", "not_found", effect_state="none")
        if agent and not rows[0]["enabled"]:  # the subtask would stay open, and this task wait for it, unseen (D-GH)
            return failure(
                f"Not created: {agent} is switched off, so nobody would do it. "
                f"Do it another way, or say in your result what needs {agent}.",
                "refused",
                effect_state="none",
            )
        try:
            child = await self.ex.db.rpc(
                "task_split", p_parent=self.task_id(), p_agent=rows[0]["id"], p_title=title, p_body=body
            )
        except APIError as e:  # no route, among others: the caller learns why
            return failure(f"Not created: {e.message}", str(e.code), effect_state="none")
        who = agent or self.ex.agent.get("slug", "this agent")
        return ToolResult(f"Subtask {child} created for {who}.", effect_state="completed")

    async def agent_list(self) -> ToolResult:
        """Every Agent with its group and whether this one may message it."""
        db = self.ex.db
        agents = await db.select("agents", order="slug")
        slugs = {a["id"]: a["slug"] for a in agents}
        groups = {  # the group's name, duty and manager
            g["id"]: f"{g['name']} ({g['duty']}; manager {slugs.get(g['manager_agent_id'], 'none')})"
            for g in await db.select("agent_groups")
        }
        routes = {r["to_agent"] for r in await db.select("agent_routes", from_agent=self.ex.id)}
        # the tree needs no route: the parent and the children (D-GH)
        routes |= {a["id"] for a in agents if self.ex.id in (a["id"], a["parent_id"])}
        routes |= {a["parent_id"] for a in agents if a["id"] == self.ex.id and a["parent_id"]}
        lines = []
        for a in agents:
            fields = (
                a["slug"],
                a["name"],
                groups.get(a["group_id"], "-"),
                "route from you: " + ("yes" if a["id"] in routes else "no"),
                "enabled" if a["enabled"] else "disabled",
            )
            lines.append(" | ".join(printable(str(f), newlines=False) for f in fields))
        return ToolResult("\n".join(lines), effect_state="none")

    def effect_key(self, name: str, args: dict) -> str:
        """D-BQ: the same call of the same task (a resumed run keeps it) gets the same key. Made from the
        run's oldest task, not the turn's: an owner interrupt adds tasks, and a repeated call must key the same."""
        return hashlib.sha256(f"{require_run(self.work).tasks[0]['id']}\0{name}\0{_canon(args)}".encode()).hexdigest()

    async def task_done(self, result: str) -> ToolResult:
        return await self._close("done", {"result": result})

    async def task_failed(self, reason: str) -> ToolResult:
        return await self._close("failed", {"reason": reason})

    async def _close(self, state: Literal["done", "failed"], result: dict) -> ToolResult:
        if await approvals.pending(self.ex.db, [t["id"] for t in require_run(self.work).tasks]):
            # the owner's decision would have no task left to act on
            return failure(approvals.PENDING_REFUSAL, "approval_pending", effect_state="none")
        await self.ex.close(require_run(self.work), state, result)
        return ToolResult(f"The task is closed as {state}.", effect_state="completed")

    # ToolEvents

    def progress(self) -> None:
        """The provider's stream delivered an item (any kind), or a tool started or finished."""
        if self.work:
            self.ex.mark_progress([t["id"] for t in self.work.tasks])

    async def started(self, call_id: str, name: str, args: dict) -> None:
        async with self._starting:
            await self._start(call_id, name, args)

    async def _start(self, call_id: str, name: str, args: dict) -> None:
        work, ledger = self.work, self.ex.ledger
        if work is None:  # nothing would record it: the provider refuses the call
            raise RuntimeError("tool call outside a run")
        if self.ex.core_run:
            await self.ex.core_run.before_tool(work)
        await self.ex.flush(work)  # keep the transcript in order: text said before the call comes first
        invocation = current_invocation()
        spec = invocation.spec if invocation else next((t for t in self.tools if t.name == name), None)
        effect = spec.effect if spec else True  # a tool Clark does not define (a CLI built-in): assume an effect
        try:
            ledger_id = await ledger.begin_call(work.session, self.task_id(), name, effect, work.run)
        except LeaseLost:  # a provider may turn this into a tool result: the wake ends the run at once
            log.warning("lost task %s to the stall sweep", self.task_id())
            self.ex.wake()
            raise
        self.calls[call_id] = (ledger_id, work.session, work.run)
        self.live.add(call_id)  # a tool may run as long as it needs (D-AE): it keeps the task beating
        self.progress()
        if name == "device_task":
            self._device_calls.setdefault(_canon(args), []).append(call_id)
        await ledger.append(work.session, "tool_call", {"id": call_id, "name": name, "args": args, "call": ledger_id})

    async def usage(self, provider: str, model: str, usage: Usage) -> None:
        """One usage row per model call, against the task whose input started the turn."""
        work = require_run(self.work)
        work.last_input = (
            usage.context if usage.context is not None else usage.input + usage.cache_read + usage.cache_write
        )
        await self.meter().usage(provider, model, usage)

    def meter(self) -> Metered:
        """Records the model calls of this run's task, also those a tool makes (the device loop)."""
        return Metered(
            self.ex.db, agent_id=self.ex.id, task_id=self.task_id(), session_id=require_run(self.work).session
        )

    async def finished(self, call_id: str, name: str, result: ToolResult) -> None:
        for waiting in self._device_calls.values():  # a handler that never ran device_run (a refusal)
            if call_id in waiting:
                waiting.remove(call_id)
        if call_id not in self.calls:
            log.warning("result of unknown tool call %s (%s) ignored", call_id, name)
            return
        ledger_id, session, run = self.calls.pop(call_id)
        self.live.discard(call_id)
        self.progress()
        try:
            await self.ex.ledger.end_call(ledger_id, result.details(), run)
        except LookupError:
            log.warning("result of tool call %s ignored: already finished", ledger_id)
            return
        except LeaseLost:
            log.warning("result of tool call %s ignored: its run lost the task", ledger_id)
            return
        await self.ex.ledger.append(session, "tool_result", {"id": call_id, "output": result.text})


def _canon(args: dict) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=False)
