"""An Agent's tasks and their records (D-FQ): the closed tasks a page at a time, and one task with its runs, what
started it and the tasks it handed on."""

import asyncio
from collections import Counter
from collections.abc import Awaitable
from contextlib import suppress
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import pairwise
from typing import cast

from pydantic import model_validator

from clark.kernel import agents
from clark.kernel.db import Db
from clark.kernel.rows import Row
from clark.kernel.status import stalled
from clark.trigger import schedule
from clark.ui_api import home, ops

WEEK = 7  # days of a trigger's bars
KEPT = 30  # days finished events are kept: how far back a trigger's `last` goes
HEAVIEST = 8
CLOSED = ["done", "failed"]


def line(task: Row, waits: dict[str, str]) -> str:
    """The second line of a task's row: what it waits for, else how it ended, else its text."""
    if task["id"] in waits:
        return f"{waits[task['id']]} waits for your approval"
    result = task["result"]
    if isinstance(result, dict):
        result = " ".join(str(v) for v in result.values())
    text = str(result or task["body"] or "").strip()
    return text.splitlines()[0][:200] if text else ""


def row(task: Row, waits: dict[str, str]) -> dict:
    return {k: task[k] for k in ("id", "title", "state", "created_at", "closed_at")} | {
        "parent": task["parent_id"],
        "asks": task["id"] in waits,
        "line": line(task, waits),
    }


def asks(pending: list[dict]) -> dict[str, str]:
    """Per task that waits for the owner: what it asks. `pending`: the waiting approvals, oldest first."""
    return {r["task_id"]: r["summary"] for r in pending}


def midnight(zone: tzinfo) -> datetime:
    """Today's start in `zone`, the owner's: a page's "today"."""
    return datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)


class Closed(ops.Page):
    agent: str


@ops.op("tasks.page", Closed, wakes=False)
async def tasks_page(db: Db, args: Closed, caller: ops.Caller) -> dict:
    """Closed tasks, newest first, each with the owner's day it closed on; the first page counts today and yesterday."""
    agent = (await agents.row(db, args.agent))["id"]
    zone = await home.owner_zone(db)
    rows = await ops.newest(
        db, "tasks", "closed_at", args.limit, before=args.before, in_={"state": CLOSED}, agent_id=agent
    )
    if (
        len(rows) == args.limit
    ):  # a cancelled tree closes at one time: the next page's `before` would skip the rest of it
        have = {t["id"] for t in rows}
        tied = await db.select("tasks", in_={"state": CLOSED}, agent_id=agent, closed_at=rows[-1]["closed_at"])
        rows += [t for t in tied if t["id"] not in have]

    def day(at: str) -> str:
        return datetime.fromisoformat(at).astimezone(zone).date().isoformat()

    out: dict = {"tasks": [row(t, {}) | {"day": day(t["closed_at"] or "")} for t in rows]}
    if args.before:
        return out
    start = midnight(zone)
    before = start - timedelta(days=1)
    recent = await db.select(
        "tasks", columns="closed_at", gt={"closed_at": before.isoformat()}, in_={"state": CLOSED}, agent_id=agent
    )
    days = Counter(day(t["closed_at"] or "") for t in recent)
    today, yesterday = start.date().isoformat(), before.date().isoformat()
    return out | {"today": today, "yesterday": yesterday, "done_today": days[today], "done_yesterday": days[yesterday]}


class Record(ops.Args):
    id: str | None = None  # a task
    session: str | None = None  # Clark's conversation: a session without a task

    @model_validator(mode="after")
    def one(self) -> "Record":
        if (self.id is None) == (self.session is None):
            raise ValueError("give id or session")
        return self


@ops.op("task.record", Record, wakes=False)
async def task_record(db: Db, args: Record, caller: ops.Caller) -> dict:
    if args.session:
        runs = await _runs(db, id=args.session)
        if not runs:
            raise ops.not_found("Session", args.session)
        return {"task": None, "runs": runs, "cause": None, "children": [], "approvals": []}
    found = await db.select("tasks", id=args.id)
    if not found:
        raise ops.not_found("Task", args.id or "")
    task = found[0]
    slugs = asyncio.ensure_future(ops.agent_slugs(db))  # `_cause` needs it too
    pending, children, clock, stall, runs, cause, names = await asyncio.gather(
        db.select(
            "approvals", order="created_at", columns="id,tool,task_id,summary", task_id=task["id"], state="pending"
        ),
        db.select("tasks", order="created_at", columns="id,title,state,agent_id", parent_id=task["id"]),
        db.rpc("db_now"),
        db.setting("tasks.stall_seconds"),
        _runs(db, task_id=task["id"]),
        _cause(db, task, slugs),
        slugs,
    )
    waits, now = asks(pending), datetime.fromisoformat(clock)
    return {
        "task": row(task, waits) | {"stalled": stalled(task, now, stall)},
        "runs": runs,
        "cause": cause,
        "children": [
            {"id": c["id"], "title": c["title"], "state": c["state"], "agent": names.get(c["agent_id"])}
            for c in children
        ],
        "approvals": [{"id": p["id"], "tool": p["tool"], "summary": p["summary"]} for p in pending],
    }


async def _runs(db: Db, **eq) -> list[dict]:
    """The sessions, oldest first, each with its tokens and its number of tool calls."""
    rows = await db.select("sessions", order="started_at", **eq)
    ids = [r["id"] for r in rows]
    usage, tools = await asyncio.gather(
        db.select("usage", columns="session_id,input,output,cache_read,cache_write", in_={"session_id": ids}),
        db.select("tool_calls", columns="session_id", in_={"session_id": ids}),
    )
    used: Counter[str] = Counter()
    for u in usage:
        used[u["session_id"]] += sum(home.usage_tokens(u))
    calls = Counter(c["session_id"] for c in tools)
    return [
        {k: r[k] for k in ("id", "provider", "model", "started_at", "ended_at")}
        | {"tokens": used[r["id"]], "tool_calls": calls[r["id"]]}
        for r in rows
    ]


async def _cause(db: Db, task: Row, slugs: Awaitable[dict[str, str]]) -> dict | None:
    """What started the task: a trigger's event, a message (the owner's or an Agent's), or the task it is a part of."""
    if task["origin_event_id"]:
        events = await db.select("events", columns="body,source,trigger_id", id=task["origin_event_id"])
        if events:
            e = events[0]
            kinds = await db.select("triggers", columns="kind", id=e["trigger_id"]) if e["trigger_id"] else []
            return {"kind": "trigger", "from": kinds[0]["kind"] if kinds else e["source"], "text": e["body"]}
    if task["origin_message_id"]:
        messages = await db.select("messages", columns="body,from_agent", id=task["origin_message_id"])
        if messages:
            sender = messages[0]["from_agent"]
            return {
                "kind": "agent" if sender else "message",
                "from": (await slugs).get(sender or ""),
                "text": messages[0]["body"],
            }
    if task["parent_id"]:
        parent = await db.select("tasks", columns="agent_id,title", id=task["parent_id"])
        if parent:
            return {
                "kind": "agent",
                "from": (await slugs).get(parent[0]["agent_id"]),
                "text": task["body"] or task["title"],
            }
    return None


async def request_details(db: Db, rows: list[dict]) -> list[dict]:
    """Waiting approvals with their task's title and the owner's words behind it: the task's origin message, else that
    of the task it is a part of."""
    tasks: dict[str, Row] = {}
    want = {r["task_id"] for r in rows}
    for _ in range(10):  # one read per level of subtasks, for all the rows at once; the bound only ends a loop
        found = await db.select("tasks", columns="id,parent_id,origin_message_id,title", in_={"id": sorted(want)})
        tasks |= {t["id"]: t for t in found}
        want = {t["parent_id"] for t in found if t["parent_id"] and not t["origin_message_id"]} - tasks.keys()

    def origin(task_id: str | None) -> str | None:
        for _ in range(10):
            t = tasks.get(task_id or "")
            if not t or t["origin_message_id"]:
                return t["origin_message_id"] if t else None
            task_id = t["parent_id"]
        return None

    origins = {r["id"]: origin(r["task_id"]) for r in rows}
    said = await db.select(
        "messages", columns="id,body", is_null=("from_agent",), in_={"id": [m for m in origins.values() if m]}
    )
    words = {m["id"]: m["body"] for m in said}
    return [
        r | {"title": tasks.get(r["task_id"], {}).get("title"), "asked": words.get(origins[r["id"]] or "")}
        for r in rows
    ]


async def heaviest(db: Db, rows: list[dict]) -> list[dict]:
    """The tasks that used the most tokens in these usage rows."""
    used: Counter[str] = Counter()
    for r in rows:
        if r["task_id"]:
            used[r["task_id"]] += sum(home.usage_tokens(r))
    top = dict(used.most_common(HEAVIEST))
    tasks = await db.select("tasks", columns="id,title,created_at", in_={"id": list(top)})
    return sorted(
        ({"id": t["id"], "title": t["title"], "at": t["created_at"], "tokens": top[t["id"]]} for t in tasks),
        key=lambda t: -t["tokens"],
    )


async def trigger_facts(db: Db, agent_id: str, triggers: list[dict], zone: tzinfo) -> dict[str, dict]:
    """Per trigger of the Agent: its events on each of the last WEEK days (today last), its newest one of the last KEPT
    days, and an enabled schedule's next time. One read, its size set by the triggers alone: PostgREST counts the
    events."""
    if not triggers:
        return {}
    today = midnight(zone)
    midnights = [today + timedelta(days=i) for i in range(1 - WEEK, 2)]  # each day's start, then tomorrow's
    counts = [f"d{i}:events(count)" for i in range(WEEK)]
    q = (
        db.client.table("triggers")
        .select(",".join(["id", *counts, "last:events(created_at)"]))
        .eq("agent_id", agent_id)
    )
    for i, (start, end) in enumerate(pairwise(midnights)):
        q = q.gte(f"d{i}.created_at", start.isoformat()).lt(f"d{i}.created_at", end.isoformat())
    q = q.gt("last.created_at", (datetime.now(UTC) - timedelta(days=KEPT)).isoformat())
    q = q.order("created_at", desc=True, foreign_table="last").limit(1, foreign_table="last")  # per trigger
    found = {r["id"]: r for r in cast(list[dict], (await q.execute()).data)}
    out = {}
    for t in triggers:
        slot = None
        if t["kind"] == "schedule" and t["enabled"]:
            with suppress(Exception):  # one bad row must not take the page down (as `trigger.loops.tick`)
                slot = schedule.next_slot(t["spec"], t["cursor"] or {"last_slot": t["created_at"]})
        r = found.get(t["id"])  # none: removed since the list was read
        out[t["id"]] = {
            "week": [r[f"d{i}"][0]["count"] if r else 0 for i in range(WEEK)],
            "last": r["last"][0]["created_at"] if r and r["last"] else None,
            "next": slot and slot.isoformat(),
        }
    return out
