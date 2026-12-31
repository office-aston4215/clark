"""Owner approvals: a tool the owner listed under `permissions.approval` does not run when the model calls it.
`gate` swaps its handler for one that files a pending `approvals` row and tells the model to wait; the task waits.
The owner decides (the app's approval cards, `approval.decide`); the next run of the task takes each approved row once
(`approval_take`), runs the stored call through `run_tool` and tells the model every decision as one user item
(`run_decided`)."""

import asyncio
import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from clark.agent.context import ToolContext
from clark.agent.ledger import NOW
from clark.common.text import fenced, printable
from clark.kernel.db import Db
from clark.kernel.execution import bind_invocation
from clark.kernel.permissions import approval_required
from clark.kernel.tool_result import ToolResult
from clark.kernel.toolspec import ToolSpec
from clark.providers.base import run_tool

if TYPE_CHECKING:
    from clark.agent.conversation import ConversationContext
    from clark.agent.run.state import RunState
    from clark.agent.run.task_run import TaskRuns

log = logging.getLogger(__name__)

# System text is English (owner ruling 2026-12-11).
APPROVAL_WAIT = (
    "Waiting for the owner's approval: {summary}. Do not close the task; end your turn. "
    "The decision and the result come back as a new input."
)
PENDING_REFUSAL = (
    "The task is not closed: a call is waiting for the owner's approval. End your turn without closing it; "
    "the decision comes back as a new input."
)
DECIDED = ("executed", "failed", "denied", "outcome_unknown")  # states the agent is told of, once
NOT_RUN = {
    "denied": "the owner denied it; the call was not run.",
    "outcome_unknown": "the owner approved it, but the run ended while the call was running; whether it took "
    "effect is not known (outcome_unknown). Check before repeating.",
}


def permission_name(spec: ToolSpec) -> str:
    """The name `permissions.approval` uses for a tool: its own `permission` (an MCP tool keeps `mcp.<server>.<tool>`,
    which its SDK-safe name cannot give back), else its name."""
    return spec.permission or spec.name


def summary(name: str, args: dict) -> str:
    """The one line the owner reads: the tool and its arguments."""
    return printable(f"{name}: {json.dumps(args, ensure_ascii=False, default=str)}", newlines=False)


def gate(agent_row: dict, specs: list[ToolSpec], ctx: ToolContext) -> list[ToolSpec]:
    """Every spec the agent's `permissions.approval` lists files a request instead of running."""
    listed = set(approval_required(agent_row))
    return [_gated(agent_row["id"], s, ctx) if permission_name(s) in listed else s for s in specs]


def _gated(agent_id: str, spec: ToolSpec, ctx: ToolContext) -> ToolSpec:
    validator = Draft202012Validator(spec.schema)

    async def ask(args: dict) -> ToolResult:
        if error := best_match(validator.iter_errors(args)):  # stored args run later: they must fit the tool now
            where = "/".join(str(p) for p in error.absolute_path)
            raise ValueError(f"invalid arguments for {spec.name}: {where + ': ' if where else ''}{error.message}")
        line = summary(spec.name, args)
        row = {
            "agent_id": agent_id,
            "task_id": ctx.task_id(),
            "session_id": ctx.session_id(),
            "tool": spec.name,
            "args": args,
            "summary": line,
        }
        await ctx.db.insert("approvals", row)
        return ToolResult(APPROVAL_WAIT.format(summary=line), effect_state="none")

    # effect False: this call only files the request; the effect is recorded when the approved call runs
    return replace(spec, approval=True, handler=ask, direct=spec.handler, effect=False)


async def settle_executing(db: Db, agent_id: str, approval_id: str | None = None) -> None:
    """A call that was running has an unknown outcome and never runs again. At executor start this is every executing
    row of the Agent (an older process of the same Agent still finishing loses its final write: at most once holds);
    with `approval_id`, that one row."""
    eq: dict[str, Any] = {"id": approval_id} if approval_id else {}
    await db.update(
        "approvals",
        {"state": "outcome_unknown", "outcome": {"state": "outcome_unknown"}},
        agent_id=agent_id,
        state="executing",
        **eq,
    )


async def pending(db: Db, task_ids: list[str]) -> bool:
    """A request of these tasks still waits for the owner."""
    return bool(await db.select("approvals", in_={"task_id": task_ids}, state="pending"))


async def outstanding(db: Db, task_id: str) -> bool:
    """A decision the task has not acted on: approved and not taken, or decided and not told to the agent."""
    return bool(
        await db.select("approvals", task_id=task_id, is_null=("reported_at",), in_={"state": ["approved", *DECIDED]})
    )


async def untold(db: Db, task_ids: list[str]) -> list[dict]:
    """The owner's decisions on these tasks' calls that the agent was not told of yet, oldest first."""
    return await db.select(
        "approvals",
        order="created_at",
        is_null=("reported_at",),
        in_={"task_id": task_ids, "state": ["approved", *DECIDED]},
    )


async def run_decided(
    ex: "TaskRuns", conv: "ConversationContext", work: "RunState", rows: list[dict] | None = None
) -> None:
    """For the run's tasks: take and run each approved row, then tell the agent every decided row not yet told. `rows`:
    `untold` as the run read it."""
    db, ran = ex.db, False
    ids = [t["id"] for t in work.tasks]
    for row in await untold(db, ids) if rows is None else rows:
        if row["state"] == "approved":
            # The take uses the approval up: not before its MCP server, which may still be starting, lists the tool.
            while ex.mcp and all(t.name != row["tool"] for t in conv.tools) and await ex.mcp.starting(row["tool"]):
                ex.mark_progress(ids)
                conv.sync_tools()
            if not await db.rpc("approval_take", p_id=row["id"], p_run=work.run):
                continue  # another taker has it, or this run no longer holds the task
            ran = True
            await _execute(ex, conv, work, row)
        await _tell(ex, work, row)
    if ran:  # the call and its result are items the first turn has not read
        work.items, work.fresh = None, False


async def _execute(ex: "TaskRuns", conv: "ConversationContext", work: "RunState", row: dict) -> None:
    """The stored call runs as an ordinary call of the run (`run_tool`: ledger, items, live, beats, lease). Whatever
    ends it after the take but a result, the row leaves `executing` as outcome_unknown, unreported: the next run
    tells."""
    spec = next((t for t in conv.tools if t.name == row["tool"]), None)
    failed = spec is None

    async def run(args: dict) -> ToolResult:
        nonlocal failed
        try:
            result = await (spec.direct or spec.handler)(args)  # type: ignore[union-attr]
            failed = not result.ok
            return result
        except Exception:
            failed = True
            raise  # run_tool turns it into the call's result

    ungated = replace(spec, handler=run, effect=True, approval=False) if spec else None
    try:
        with ex.uncut(), bind_invocation(row["task_id"], ungated):
            output = await run_tool(
                [ungated] if ungated else [], conv, f"approval-{row['id']}", row["tool"], row["args"]
            )
            row["state"], row["outcome"] = ("failed" if failed else "executed"), output.details()
            await ex.db.update(
                "approvals",
                {"state": row["state"], "outcome": row["outcome"], "executed_at": NOW},
                id=row["id"],
                state="executing",
            )
    except BaseException:
        try:
            await asyncio.shield(settle_executing(ex.db, ex.id, row["id"]))
        except Exception:
            log.exception("settling approval %s failed; the next start settles it", row["id"])
        raise


async def _tell(ex: "TaskRuns", work: "RunState", row: dict) -> None:
    head = f"Owner's decision on {row['tool']} (approval {row['id']}): "
    if row["state"] in NOT_RUN:
        text = f"{head}{NOT_RUN[row['state']]}\n{fenced('the request', row['summary'])}"
    else:
        text = head + (
            "approved and run; its result is the tool result above."
            if row["state"] == "executed"
            else "approved, but the call failed; see the tool result above."
        )
    if not any(i["content"].get("approval_id") == row["id"] for i in work.items or []):
        item = await ex.ledger.append(work.session, "user", {"text": text, "approval_id": row["id"]})
        if work.items is not None:
            work.items.append(item)
    await ex.db.update("approvals", {"reported_at": NOW}, id=row["id"])
