"""The input items a run puts into its transcript for the model to read: the messages, events and subtasks its tasks
came from, and the notes on calls and device tasks an earlier run left behind."""

import asyncio
import contextlib
from typing import NamedTuple

from clark.agent.ledger import LeaseLost, Ledger
from clark.agent.run.reports import agent_name
from clark.common.text import fenced, printable
from clark.kernel.db import Db
from clark.kernel.rows import DeviceRow, MessageRow
from clark.kernel.tool_result import failure
from clark.providers.base import together

UNFINISHED_NOTE = "These calls started and have no recorded result; check before repeating: "
DEVICE_LATE_NOTE = "The device_task call {call} ended after its turn was stopped: "


class Origin(NamedTuple):
    """What started a task: an event, a message with its sender, or neither (a subtask, a task the owner opened)."""

    event: dict | None
    message: MessageRow | None
    devices: list[DeviceRow]  # the device a spoken message came from; none once it is removed
    sender: str


async def read_origin(db: Db, task: dict) -> Origin:
    event = message = None
    devices, sender = [], ""
    if task["origin_event_id"]:
        (event,) = await db.select("events", id=task["origin_event_id"])
    if task["origin_message_id"]:
        (message,) = await db.select("messages", id=task["origin_message_id"])
        sender = await agent_name(db, message["from_agent"])
        if message.get("spoken") and message["device_id"]:
            devices = await db.select("devices", id=message["device_id"])
    return Origin(event, message, devices, sender)


def event_text(event: dict) -> str:
    return f"Event from {event['source']}:\n" + fenced(event["source"], event["body"])


def message_text(agent_id: str, message: MessageRow, devices: list[DeviceRow], sender: str) -> str:
    """The origin message as `agent_id` reads it."""
    if message.get("spoken"):  # the device's own name, not the owner's text: one printable line (C-M1)
        device = printable(devices[0]["name"], newlines=False) if devices else "a removed device"
        return f"Spoken message from {sender} (on {device}):\n{message['body']}"
    kind = {"error": "Error report", "result": "Task result", "notice": "Notice"}.get(message["kind"], "Message")
    other = message["from_agent"] not in (None, agent_id)  # another Agent's words: fenced, as a subtask's
    return f"{kind} from {sender}:\n" + (fenced(sender, message["body"]) if other else message["body"])


async def held_in_session(db: Db, session: str, message_ids: list[str]) -> set[str]:
    """The ids among `message_ids` that an item of any segment of the session already holds."""
    if not message_ids:
        return set()
    rows = await db.select(
        "transcript_items", session_id=session, in_={"content->>message_id": message_ids}, columns="content"
    )
    return {r["content"]["message_id"] for r in rows}


async def subtask_rows(db: Db, tasks: list[dict]) -> list[tuple[dict | None, list[dict]]]:
    """Per task: its parent, and its children that closed."""

    async def rows(task: dict) -> tuple[dict | None, list[dict]]:
        parent, children = await together(
            db.select("tasks", in_={"id": [task["parent_id"]] if task.get("parent_id") else []}),
            db.select("tasks", order="closed_at", parent_id=task["id"], in_={"state": ["done", "failed"]}),
        )
        return (parent[0] if parent else None), children

    return await together(*(rows(t) for t in tasks))


async def add_subtasks(
    db: Db, agent_id: str, tasks: list[dict], rows: list[tuple[dict | None, list[dict]]], items: list[dict], add
) -> bool:
    """From the tasks' `subtask_rows`: a child task's own input, once; and, for a parent, one item per child
    closed that its transcript does not hold yet (`subtask_id`). A child's text came from another
    Agent when its parent's Agent differs: fenced. True when a child's result was added."""
    seen = {i["content"].get("subtask_id") for i in items} | {i["content"].get("subtask_of") for i in items}
    added = False
    for task, (parent, children) in zip(tasks, rows, strict=True):
        if parent and task["id"] not in seen:
            sender = await agent_name(db, parent["agent_id"])
            body = task.get("body") or ""
            body = fenced(sender, body) if parent["agent_id"] != agent_id and body else body
            title = printable(task["title"], newlines=False)  # another Agent's words: one line
            await add("user", {"text": f"Subtask from {sender}:\n{title}\n{body}", "subtask_of": task["id"]})
        elif (
            task.get("body")
            and task["id"] not in seen
            and not task.get("parent_id")
            and not (task.get("origin_message_id") or task.get("origin_event_id"))
        ):
            # a task the owner opened by itself (Retry on the Agents page): its body is its only input
            title = fenced("the task title", printable(task["title"], newlines=False))
            await add("user", {"text": f"Task from the owner:\n{title}\n{task['body']}", "subtask_of": task["id"]})
        for child in children:
            if child["id"] in seen:
                continue
            result = str(next(iter((child["result"] or {}).values()), ""))
            if child["agent_id"] != agent_id:
                result = fenced(await agent_name(db, child["agent_id"]), result)
            text = f"Subtask {child['title']} ({child['id']}) {child['state']}: {result}"
            await add("user", {"text": text, "subtask_id": child["id"]})
            added = True
    return added


async def unfinished_note(db: Db, tasks: list[dict], unfinished: list[dict], items: list[dict]) -> str | None:
    """The calls of dead runs the transcript does not name yet; None when it names them all."""
    noted = " ".join(i["content"].get("text", "") for i in items if i["role"] == "system")
    calls = [c for c in unfinished if c["id"] not in noted]
    if not calls:
        return None
    listing = "; ".join(f"{c['tool']} (call {c['id']}, started {c['started_at']})" for c in calls)
    if any(c["tool"] == "device_task" for c in calls):
        listing += await _device_note(db, tasks)
    return UNFINISHED_NOTE + listing


async def _device_note(db: Db, tasks: list[dict]) -> str:
    """Per device task of the run's tasks: its outcome and result, or that it is still running."""
    rows = await db.select("device_sessions", order="started_at", in_={"task_id": [t["id"] for t in tasks]})
    names = {d["id"]: d["name"] for d in await db.select("devices", in_={"id": [r["device_id"] for r in rows]})}
    lines = []
    for r in rows:
        name = printable(names.get(r["device_id"], "a removed device"), newlines=False)
        if r["ended_at"] is None:
            lines.append(f"device {name}: still running")
        else:
            result = f" {fenced('device result', r['result'])}" if r["result"] else ""
            lines.append(f"device {name}: {r['outcome']}{result}")
    return "".join(f"\n{line}" for line in lines)


async def device_late(ledger: Ledger, job: asyncio.Task, call_id: str, ledger_id: str, session: str, run: str) -> None:
    """A device task whose turn was cancelled ended: its call is finished and its result noted in its session.
    The note lands even when the provider already finished the call (LookupError): claude_sdk's interrupt
    cancels the handler and may report the call failed, without the device task's result."""
    if job.cancelled() or job.exception() is not None:
        result = failure("The device task ended without a result; device_list shows the device's state.", "lost")
    else:
        result = job.result()  # its result text is fenced by the device tool
    with contextlib.suppress(
        LookupError, LeaseLost
    ):  # already finished, or its run lost the task: the note still lands
        await ledger.end_call(ledger_id, result.details(), run)
    await ledger.append(session, "system", {"text": DEVICE_LATE_NOTE.format(call=call_id) + result.text})
