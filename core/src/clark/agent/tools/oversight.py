"""Seeing and stopping other Agents' work (D-EO, D-EP, D-GH). Core sees and cancels everything; `permissions.oversee`
gives `team` (the Agent's own subtree, with cancel) or `all` (everything, read only)."""

import random
from itertools import zip_longest

from postgrest.exceptions import APIError

from clark.agent.context import ToolContext
from clark.agent.tools.schema import text_schema
from clark.common.text import fenced, printable
from clark.kernel import agents, tasks
from clark.kernel.permissions import oversight
from clark.kernel.rows import TaskRow
from clark.kernel.status import render, snapshot
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

TASK_ID = "The task's id (system_status lists them)."
SAMPLE_CHARS = 30_000  # the audit's sample lines in all; its number lines always stay


def cut(lists: list[list[str]]) -> list[str]:
    """Whole lines of `lists`, up to SAMPLE_CHARS, one from each list in turn so that neither starves the other. Which
    ones is random: the lists come sorted by Agent, and the same Agents must not be left out every time."""
    kept, room = set(), SAMPLE_CHARS
    for turn in zip_longest(*(random.sample(range(len(x)), len(x)) for x in lists)):
        for n, i in enumerate(turn):
            if i is not None and len(lists[n][i]) < room:
                kept.add((n, i))
                room -= len(lists[n][i]) + 1
    return [line for n, x in enumerate(lists) for i, line in enumerate(x) if (n, i) in kept]


def refused(e: Exception) -> ToolResult:
    """A refusal (a rule, a bad argument or the database's own check) in words for the model."""
    text = (e.message or str(e)) if isinstance(e, APIError) else str(e)
    return failure(text, "refused", effect_state="none")


class _Oversight:
    """One Agent's view of the others' work, as its level allows: `core`, `team` or `all`."""

    def __init__(self, level: str, agent_row: dict, ctx: ToolContext):
        self.level, self.agent_row, self.ctx = level, agent_row, ctx

    async def team(self) -> set[str] | None:
        """The Agents whose work this one may see, read at each call (the tree may have changed); None: all of them."""
        if self.level != "team":
            return None
        return agents.below(await self.ctx.db.select("agents"), self.agent_row["id"]) | {self.agent_row["id"]}

    async def root(self, task_id: str, mine: set[str] | None) -> TaskRow:
        """The task; for one that is not this Agent's to see, the words for an id that does not exist."""
        rows = await self.ctx.db.select("tasks", id=task_id)
        if not rows or (mine is not None and rows[0]["agent_id"] not in mine):
            raise tasks.TaskError(f"Task {task_id} does not exist.")
        return rows[0]

    async def system_status(self, a: dict) -> ToolResult:
        status, mine = await snapshot(self.ctx.db), await self.team()
        return ToolResult(
            fenced("system status", render(status if mine is None else status.only(mine))), effect_state="none"
        )

    async def task_tree(self, a: dict) -> ToolResult:
        try:
            mine = await self.team()
            await self.root(a["task_id"], mine)
            body = "\n".join(await tasks.tree(self.ctx.db, a["task_id"], only=mine))
        except (tasks.TaskError, APIError) as e:
            return refused(e)
        return ToolResult(fenced("task tree", body), effect_state="none")  # titles are outside text

    async def task_cancel(self, a: dict) -> ToolResult:
        try:
            # the task and every open task under it (the ones `task_cancel` closes): none may be this Agent's own or a
            # superior's, whose run the cancel would end; a team's manager ends nothing outside its own subtree
            mine = await self.team()
            top = await self.root(a["task_id"], mine)
            owners, ids = {top["agent_id"]}, [top["id"]]
            while ids:  # ponytail: one read per level, as `tasks.tree`
                under = await self.ctx.db.select("tasks", in_={"parent_id": ids})
                owners |= {t["agent_id"] for t in under if t["state"] not in ("done", "failed")}
                ids = [t["id"] for t in under]
            if owners & (
                agents.above(await self.ctx.db.select("agents"), self.agent_row["id"]) | {self.agent_row["id"]}
            ):
                return failure(
                    "That task, or an open task under it, is yours or a superior's: answer or finish it instead.",
                    "refused",
                    effect_state="none",
                )
            if mine is not None and owners - mine:
                return failure(
                    "That task has open subtasks outside your team: ask your superior with tell_manager, who "
                    "may be able to cancel it.",
                    "refused",
                    effect_state="none",
                )
            reason = a["reason"]
            # the result calls every cancel the owner's; a blank one is refused
            if self.level != "core" and reason.strip():
                reason = f"{self.agent_row['slug']}: {reason}"
            out = await tasks.cancel(self.ctx.db, a["task_id"], reason)
        except (tasks.TaskError, APIError) as e:
            return refused(e)
        return ToolResult(
            f"Cancelled {out['cancelled']} task(s): {a['task_id']} and its open subtasks.", effect_state="completed"
        )

    async def work_report(self, a: dict) -> ToolResult:
        days = a.get("days")
        # 30: a taken event is deleted after 30 days, and its task no longer counts as an event task
        if type(days) is not int or not 1 <= days <= 30:  # bool is an int
            return failure("days must be a whole number from 1 to 30.", "invalid", effect_state="none")
        try:
            r = await self.ctx.db.rpc("work_report", p_days=days)
        except APIError as e:
            return refused(e)
        numbers = [
            f"{x['agent']}: done {x['done']}, failed {x['failed']}, restarts {x['restarts']}, "
            f"median {x['median_seconds'] if x['median_seconds'] is not None else '-'} s, closed without a word {x['quiet']}, "
            f"tokens in {x['input']}, out {x['output']}, read from cache {x['cache_read']}"
            for x in r["agents"]
        ]
        samples = [
            [
                f"{kind} {x['id']} {x['agent']} {x['closed_at']}: {printable(x['title'], newlines=False)} -> "
                f"{printable(x['result'], newlines=False)}"
                for x in r[kind]
            ]
            for kind in ("quiet", "failed")
        ]
        shown = cut(samples)
        body = "\n".join(numbers) + "\n" + fenced("work samples", "\n".join(shown) or "none")  # outside text
        if left := sum(map(len, samples)) - len(shown):
            body += f"\n{left} samples left out to keep this short."
        return ToolResult(body, effect_state="none")


def oversight_tools(agent_row: dict, ctx: ToolContext) -> list[ToolSpec]:
    level = "core" if agent_row.get("human_channel") else oversight(agent_row)
    if level is None:
        return []
    seen = _Oversight(level, agent_row, ctx)
    whose = "your team's" if level == "team" else "the system's"
    limit = " Refused when an open subtask is outside your team." if level == "team" else ""
    tools = [
        ToolSpec(
            "system_status",
            f"The state now, {whose} part of it: emergency stop, processes and their last heartbeats, unfinished tasks "
            "(id, Agent, state, age, restarts), pending approvals, failing events, error reports not read yet, devices, "
            "last backup.",
            {"type": "object", "properties": {}},
            seen.system_status,
            effect=False,
        ),
        ToolSpec(
            "task_tree",
            "A task and its subtasks (up to 100): id, Agent, state, age, last beat, restarts and title of each.",
            text_schema({"task_id": TASK_ID}),
            seen.task_tree,
            effect=False,
        ),
    ]
    if level != "all":
        tools.append(
            ToolSpec(
                "task_cancel",
                "Cancel an Agent's task and its open subtasks: they close as failed with your reason, their pending "
                "approvals are denied and the run holding them stops. Not for your own tasks." + limit,
                text_schema({"task_id": TASK_ID, "reason": "Why; the task's result says it."}),
                seen.task_cancel,
                effect=True,
            )
        )
    else:
        tools.append(
            ToolSpec(
                "work_report",
                "Every Agent's work over the last days: tasks done and failed, restarts, median duration, event tasks "
                "closed without a word, tokens; and random samples of the silently closed and the failed ones. The median "
                "is from creation to close, waiting included; restarts count closed tasks only.",
                {
                    "type": "object",
                    "properties": {"days": {"type": "integer", "description": "1 to 30."}},
                    "required": ["days"],
                },
                seen.work_report,
                effect=False,
            )
        )
    return tools
