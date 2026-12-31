"""What an Agent tells the others when a run ends: the result to whoever asked, a failure to its superior. `report` is
the Agent's own `TaskRuns._report`."""

import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from postgrest.exceptions import APIError

from clark.agent.ledger import Ledger
from clark.agent.run.state import NO_REPLY, RunState
from clark.common.text import printable
from clark.kernel.db import Db
from clark.providers.base import BadModel

log = logging.getLogger(__name__)

NO_RESULT_REASON = "Agent ended without a result"
FAILING_TEXT = (
    "Event {id} from {source} failed twice ({error}); it is offered again with backoff (30 s doubling to 1 h). "
    "The Agents page lists it under the Agent's events."
)
# a report quotes at most this much of a title or a message: a report becomes its reader's next task, titled by it
TITLE_CHARS = 200

Report = Callable[..., Awaitable[None]]  # (body, to_core=False)


async def agent_name(db: Db, agent_id: str | None) -> str:
    if agent_id is None:
        return "the owner"
    rows = await db.select("agents", id=agent_id)
    return rows[0]["slug"] if rows else agent_id


def short(text: str) -> str:
    text = printable(text, newlines=False)
    return text if len(text) <= TITLE_CHARS else text[:TITLE_CHARS] + "…"


def titles(tasks: list[dict]) -> str:
    return "Task " + ", ".join(f"'{short(t['title'])}' ({t['id']})" for t in tasks)


async def deliver(
    db: Db, ledger: Ledger, report: Report, work: RunState, state: Literal["done", "failed"], result: dict
) -> list[dict]:
    """D-S: a non-Core task's result goes to whoever sent its message, in the same transaction as the
    close (task_finish), so it is sent exactly once. A task from the owner: the result goes to Core as an
    error report (D-R). Refused (no route): it goes to the superior as one (D-GH). The task then closes
    plainly. A task started by a result, an error or a notice sends nothing back: none is a request; but an
    error or a notice whose run ended without a result is told one level up, or nobody would know of it. A
    task no message started (an event's, a subtask) sends nothing: its Agent chose whether to tell its
    superior (D-X). Returns the tasks still to close."""
    if not work.origins:
        return work.tasks
    origin = work.origins[0]
    if origin["kind"] not in NO_REPLY:
        task = work.tasks[0]
        body = f"Task {task['title']!r} {state}: {next(iter(result.values()))}"
        reason = "it came from the owner, and only Core talks to the owner"
        if origin["from_agent"] is not None:
            message = {
                "from_agent": ledger.agent_id,
                "to_agent": origin["from_agent"],
                "body": body,
                "kind": "result",
                "thread_id": origin["thread_id"],
            }
            try:
                await ledger.finish(task["id"], state, result, message, work.run)
                return []
            except APIError as e:  # anything but a refused route: the run fails, the task stays open
                if not (e.message or "").startswith("no route"):
                    raise
                reason = e.message
        # only Core talks to the owner, so what the owner started goes there and not to a superior
        await report(f"{body}\n(Not delivered to the requester: {reason}.)", to_core=origin["from_agent"] is None)
    elif origin["kind"] in ("error", "notice") and result.get("reason") == NO_RESULT_REASON:
        what = "error report" if origin["kind"] == "error" else "notice"
        await report(
            f"{titles(work.tasks)} failed: {NO_RESULT_REASON}. It was to settle this {what} from "
            f"{await agent_name(db, origin['from_agent'])}: '{short(origin['body'])}'"
        )
    return work.tasks


async def fail_events(ledger: Ledger, report: Report, tasks: list[dict], run: str, e: Exception) -> list[dict]:
    """An event task is offered again after a backoff (event_fail); the superior hears at its second failure.
    A task whose event_fail raised is parked like a message task: the stall sweep is the fallback.
    A Core run of more than one task stays whole (the sweep reopens it together, so the effect key's oldest
    task stays the same; separate backoffs would split it): its event tasks are only counted, and parked
    with the others. Returns the tasks to park."""
    mixed = len(tasks) > 1
    parked = [t for t in tasks if not t["origin_event_id"]]
    for t in tasks:
        if t["origin_event_id"]:
            try:
                event = await ledger.event_fail(t["id"], run, type(e).__name__, release=not mixed)
            except Exception:
                log.exception("event_fail of task %s failed", t["id"])
                parked.append(t)
                continue
            if mixed:
                parked.append(t)
            if event and event["attempts"] == 2:
                try:
                    await report(
                        FAILING_TEXT.format(
                            id=event["id"],
                            source=printable(event["source"], newlines=False),
                            error=type(e).__name__,
                        )
                    )
                except Exception:  # the event is offered again anyway: nothing is lost
                    log.exception("reporting the failing event %s failed", event["id"])
    return parked


async def report_failure(report: Report, tasks: list[dict], e: Exception) -> None:
    """Reported at the first failure only; retries go on without a cap, and the supervisor reports a
    task that keeps failing once its restarts reach `tasks.report_after_restarts`."""
    if first := [t for t in tasks if t["restarts"] == 0 and not t["origin_event_id"]]:
        try:
            why = (
                str(e) if isinstance(e, BadModel) else f"an error ({type(e).__name__}); details are in the agent's log."
            )
            await report(f"{titles(first)} stays open after {why}")
        except Exception:  # the tasks stay open, so the stall sweep retries them: nothing is lost
            log.exception("reporting the failure of tasks %s failed", [t["id"] for t in tasks])
