"""The agent-side record of tasks, tool calls and transcripts, thin over Db."""

from contextlib import contextmanager
from typing import Literal

from postgrest.exceptions import APIError

from clark.kernel.db import Db
from clark.kernel.execution import LeaseLost

NOW = "now"  # stored as the database's now(), as proc.py does: every age is measured on one clock


@contextmanager
def _lease():
    try:
        yield
    except APIError as e:
        if "lost its lease" in (e.message or ""):
            raise LeaseLost(e.message) from e
        raise


class Ledger:
    def __init__(self, db: Db, agent_id: str):
        self.db = db
        self.agent_id = agent_id

    async def open(self, items: list[dict]) -> list[dict]:
        """Opens a task for each item ({title, origin_message_id} or {title, origin_event_id}) in one call; an item
        whose message or event already has a task opens nothing. The agent's open and running tasks, oldest first."""
        return await self.db.rpc("tasks_open", p_agent=self.agent_id, p_items=items)

    async def claim_all(self, ids: list[str], run: str) -> None:
        """Takes the tasks for `run`: running, beating, and the only run that may write for them. A task already
        running under another run is taken over. All or none: LookupError when any is unknown or closed."""
        if not await self.db.rpc("tasks_claim", p_ids=ids, p_run=run):
            raise LookupError(f"tasks {ids} unknown or closed")

    async def beat(self, task_id: str, run: str) -> None:
        if not await self.db.rpc("task_beat", p_id=task_id, p_run=run):
            raise LeaseLost(task_id)

    async def release(self, task_id: str, run: str) -> None:
        """A running task goes back to open (its run was stopped); the stall sweep leaves open tasks alone. A run that
        lost the task changes nothing."""
        await self.db.rpc("task_release", p_id=task_id, p_run=run)

    async def event_fail(self, task_id: str, run: str, error: str, *, release: bool = True) -> dict | None:
        """The run of an event task raised: the task reopens, held until the event's backoff ends. With `release`
        False the attempt is only counted and the task stays running (its run held other tasks, which the stall sweep
        reopens together). The event row (its `attempts` counted); None when the run no longer holds the task."""
        row = await self.db.rpc("event_fail", p_task=task_id, p_run=run, p_error=error, p_release=release)
        return row if row and row.get("id") else None

    async def wait(self, task_id: str, run: str) -> bool:
        """The run ends and the task waits for an approval or a child, which wake it again (task_unwait). False when
        nothing is pending (already decided, or the run lost the task): the run ends as usual."""
        return bool(await self.db.rpc("task_wait", p_id=task_id, p_run=run))

    async def close(self, task_id: str, state: Literal["done", "failed"], result: dict, run: str) -> None:
        """`result` must be a non-empty dict; None or {} raises ValueError."""
        if not result:
            raise ValueError("a task closes only with a result")
        with _lease():
            await self.db.rpc("task_close", p_id=task_id, p_state=state, p_result=result, p_run=run)

    async def finish(
        self, task_id: str, state: Literal["done", "failed"], result: dict, message: dict, run: str
    ) -> None:
        """Sends `message` (from_agent, to_agent, body, kind, thread_id) and closes the task in one transaction
        (RPC task_finish). A refused message raises APIError and leaves the task open."""
        if not result:
            raise ValueError("a task closes only with a result")
        with _lease():
            await self.db.rpc("task_finish", p_id=task_id, p_state=state, p_result=result, p_message=message, p_run=run)

    async def begin_call(self, session_id: str, task_id: str, tool: str, effect: bool, run: str) -> str:
        row = {"session_id": session_id, "task_id": task_id, "tool": tool, "effect": effect, "run_id": run}
        with _lease():
            return (await self.db.insert("tool_calls", row))["id"]

    async def end_call(self, call_id: str, outcome: dict, run: str) -> None:
        with _lease():
            done = await self.db.update(
                "tool_calls",
                {"finished_at": NOW, "outcome": outcome, "run_id": run},
                is_null=("finished_at",),
                id=call_id,
            )
        if not done:
            raise LookupError(f"tool call {call_id} is unknown or already finished")

    async def mark_unknown(self, call_ids: list[str], run: str) -> None:
        """A call a dead run started and never finished: whether its effect happened is not known."""
        with _lease():
            for call_id in call_ids:
                await self.db.update(
                    "tool_calls",
                    {"finished_at": NOW, "outcome": {"state": "outcome_unknown"}, "run_id": run},
                    is_null=("finished_at",),
                    id=call_id,
                )

    async def unfinished_calls(self, task_id: str) -> list[dict]:
        return await self.db.select("tool_calls", order="started_at", is_null=("finished_at",), task_id=task_id)

    async def append(self, session_id: str, role: str, content: dict) -> dict:
        return await self.db.insert("transcript_items", {"session_id": session_id, "role": role, "content": content})
