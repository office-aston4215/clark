"""Helpers for tests that need one open task of a Ledger."""

import re


async def open_one(ledger, title: str, **origin) -> str:
    """Opens one task (`origin_message_id=` or `origin_event_id=` optional) and returns the id of the one for that item:
    matched by its origin id, else by its title (the newest, when a test opened the same title before)."""
    key, value = next(iter(origin.items())) if origin else ("title", title)
    return [r for r in await ledger.open([{"title": title, **origin}]) if r[key] == value][-1]["id"]


async def transcript(db, task_id: str) -> list[dict]:
    """The items of the current segment of the task's newest session."""
    session = (await db.select("sessions", order="started_at", task_id=task_id))[-1]["id"]
    segments = await db.select("session_segments", order="seq", session_id=session)
    return await db.rpc_rows("segment_items", p_session=session, p_seq=segments[-1]["seq"] if segments else 0)


async def row_ids(db, table, **eq):
    return {r["id"] for r in await db.select(table, order="id", **eq)}


async def core_snapshot(db, row):
    """What Core owns now: row ids per table, and the highest item id of each open conversation session."""
    live = await db.select("sessions", agent_id=row["id"], is_null=("ended_at", "task_id"))
    items, segments = {}, {}
    for s in live:
        rows = await db.select("transcript_items", session_id=s["id"], order="id")
        items[s["id"]] = rows[-1]["id"] if rows else 0
        segments[s["id"]] = {r["seq"] for r in await db.select("session_segments", session_id=s["id"])}
    return {
        "segments": segments,
        "tasks": await row_ids(db, "tasks", agent_id=row["id"]),
        "sessions": await row_ids(db, "sessions", agent_id=row["id"]),
        "to": await row_ids(db, "messages", to_agent=row["id"]),
        "from": await row_ids(db, "messages", from_agent=row["id"]),
        "items": items,
    }


async def core_cleanup(db, row, before):
    """Deletes what the test added: items of the sessions that already existed, then new tasks, sessions, messages."""
    for session_id, last in before["items"].items():
        for item in await db.select("transcript_items", session_id=session_id, gt={"id": last}):
            await db.delete("transcript_items", id=item["id"])
        for segment in await db.select("session_segments", session_id=session_id):  # a run makes segment 0 when missing
            if segment["seq"] not in before["segments"][session_id]:
                await db.delete("session_segments", session_id=session_id, seq=segment["seq"])
    for table, key, eq in (
        ("tasks", "tasks", {"agent_id": row["id"]}),
        ("sessions", "sessions", {"agent_id": row["id"]}),
        ("messages", "to", {"to_agent": row["id"]}),
        ("messages", "from", {"from_agent": row["id"]}),
    ):
        for new in await row_ids(db, table, **eq) - before[key]:
            await db.delete("message_content" if table == "messages" else table, id=new)


STAMP = r"\[\d{4}-\d\d-\d\d [A-Z][a-z]{2} \d\d:\d\d [^\]\n]+\]\n"  # segments._stamp, before a replayed input item


class Stamped:
    """Equal to `text` led by the time stamp a replayed input item carries (the live stack has a default zone)."""

    def __init__(self, text: str):
        self.text = text

    def __eq__(self, other):
        return isinstance(other, str) and re.fullmatch(STAMP + re.escape(self.text), other) is not None

    __hash__ = None

    def __repr__(self):
        return f"Stamped({self.text!r})"


def unstamp(text: str) -> str:
    """A replayed input item's text without its time stamp."""
    return re.sub("^" + STAMP, "", text)
