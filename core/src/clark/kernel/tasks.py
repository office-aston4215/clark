"""One task at a time, for the Agents page and Core's tools (D-EP): its tree, its cancel and its retry. A note is the
SQL function `task_note`, called as it is."""

from datetime import datetime

from clark.common.text import fenced
from clark.kernel.db import Db
from clark.kernel.rows import TaskRow
from clark.kernel.status import task_line

TREE_LIMIT = 100  # descendants shown under the root


class TaskError(ValueError):
    """A refusal in words for the owner or the model."""


async def _task(db: Db, task_id: str) -> TaskRow:
    rows = await db.select("tasks", id=task_id)
    if not rows:
        raise TaskError(f"Task {task_id} does not exist.")
    return rows[0]


async def tree(db: Db, task_id: str, only: set[str] | None = None) -> list[str]:
    """The task, then up to TREE_LIMIT descendants, each indented under its parent. `only`: the Agents whose subtasks
    are shown (D-GH); another's is left out with all that hangs under it."""
    root = await _task(db, task_id)
    slugs = {a["id"]: a["slug"] for a in await db.select("agents")}
    now = datetime.fromisoformat(await db.rpc("db_now"))
    children: dict[str | None, list[TaskRow]] = {}
    level, found = [root["id"]], 0
    while level and found <= TREE_LIMIT:  # ponytail: one read per level; a level of thousands is read whole
        rows = await db.select("tasks", order="created_at", in_={"parent_id": level})
        rows = [t for t in rows if only is None or t["agent_id"] in only]
        for t in rows:
            children.setdefault(t["parent_id"], []).append(t)
        found += len(rows)
        level = [t["id"] for t in rows]
    lines: list[str] = []

    def walk(task: TaskRow, depth: int) -> None:
        if len(lines) > TREE_LIMIT:
            return
        lines.append("  " * depth + task_line(task, slugs.get(task["agent_id"], task["agent_id"]), now))
        for child in children.get(task["id"], []):
            walk(child, depth + 1)

    walk(root, 0)
    if found > TREE_LIMIT:
        lines.append(f"... more than {TREE_LIMIT} subtasks; ask for the tree of one of them.")
    return lines


async def cancel(db: Db, task_id: str, reason: str) -> dict:
    """`task_cancel` (the task and its open subtasks), then their device sessions are asked to stop: `control()` ends
    each one. The SQL function closes tasks as `failed`, so the open sessions of closed tasks are the ones to end."""
    out = await db.rpc("task_cancel", p_id=task_id, p_reason=reason)
    held = await db.select("device_sessions", is_null=("ended_at", "stop_at"))
    closed = {
        t["id"]
        for t in await db.select(
            "tasks", columns="id", state="failed", in_={"id": [s["task_id"] for s in held if s["task_id"]]}
        )
    }
    for s in held:
        if s["task_id"] in closed:
            await db.update("device_sessions", {"stop_at": "now"}, is_null=("ended_at",), id=s["id"])
    return out


async def retry(db: Db, task_id: str, note: str | None = None) -> dict:
    """A closed task again, as a new task of the same Agent; the old one keeps its result (a task never reopens)."""
    old = await _task(db, task_id)
    if old["state"] not in ("done", "failed"):
        raise TaskError(f"Task {task_id} is not closed: cancel it first, or add a note to it.")
    result = old["result"]
    result = " ".join(str(v) for v in result.values()) if isinstance(result, dict) else str(result or "")
    carried = f"Retry of task {old['id']} ({old['title']}), which ended {old['state']}: {result}"
    if old.get("body"):
        carried += f"\nThe task was:\n{old['body']}"
    # the result is the model's, the old body maybe another Agent's: data, fenced; only the note is the owner's
    body = (f"Note from the owner: {note}\n" if note else "") + fenced("previous attempt", carried)
    return await db.insert("tasks", {"agent_id": old["agent_id"], "title": old["title"], "body": body})
