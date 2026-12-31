"""Writing an event for a trigger's Agent, and reporting a trigger that cannot deliver (D-R). Shared by every process
that emits events: processes never import each other's code."""

from clark.common.text import fenced
from clark.kernel.google import GoogleError


def with_note(body: str, note: str | None, by_owner: bool) -> str:
    """`body` with the trigger's note after it, fenced. The note is what whoever made the trigger wants done when it
    fires; it is their words, not the woken Agent's and not Clark's, so it goes in as data (D-AG) and says whose it
    is. Fenced even when the owner wrote it: the whole body is fenced again where the Agent reads it, so the inner
    fence is what keeps a note from forging the lines around it."""
    if not note:
        return body
    whose = "the owner" if by_owner else "the Agent that made this trigger"
    return f"{body}\nWhat {whose} asked for when this trigger fires:\n{fenced('trigger note', note)}"


async def emit(
    db, trigger: dict, *, dedup: str, body: str, payload: dict, allowed=None, source: str | None = None
) -> dict | None:
    """One event for the trigger's Agent; None when it is a duplicate or cannot be delivered. The body's first
    line is a short title, for the Agent reading it (the task title is Clark's own, D-AG), and the trigger's note
    comes after it. Nothing is written for a
    trigger that is now disabled or gone (with its Agent): a read in flight then drops what it found (D-AR). Only a
    change between this check and the insert can still let one item through. `allowed(db, trigger)`, when given, is the
    kind's own permission check (the Google kinds' stays with `system`); a False drops the event. `source` is the
    event's source (default the trigger's kind); the dedup key keeps the kind's prefix."""
    kind = trigger["kind"]
    # The note comes from this read, not from the caller's dict: a loop may have read its triggers long ago.
    rows = await db.select("triggers", id=trigger["id"], enabled=True)
    if not rows:
        return None
    if allowed is not None and not await allowed(db, trigger):
        return None
    row = {
        "agent_id": trigger["agent_id"],
        "trigger_id": trigger["id"],
        "source": source or kind,
        # `note_by_owner`, not `created_by is None`: that column goes null when the Agent that made the trigger is
        # removed, and the note would then be read as the owner's own words.
        "body": with_note(body, rows[0].get("note"), bool(rows[0].get("note_by_owner"))),
        "payload": payload,
        "dedup_key": f"{kind}:{trigger['id']}:{dedup}",
    }
    return await db.insert_new("events", row, "dedup_key")


async def tell(db, trigger: dict, text: str) -> None:
    """The error message to the Agent's superior that `problem` writes, without storing a problem."""
    to = await db.superior(trigger["agent_id"])
    await db.insert(
        "messages",
        {
            "from_agent": trigger["agent_id"],
            "to_agent": to,
            "kind": "error",
            "body": f"Trigger {trigger['id']} ({trigger['kind']}): {text}",
        },
    )


async def problem(db, trigger: dict, text: str, same: str = "") -> None:
    """Reports the problem once per run of failures (an error from the receiving Agent to its superior, D-GH), then
    stores it on the row and in `trigger`. A problem already standing from the same source (its text starts with `same`)
    is only updated: a new reason alone (ConnectError, then ReadTimeout) is not a new report."""
    current = trigger.get("problem")
    if text == current:
        return
    if not (same and current and current.startswith(same)):
        await tell(db, trigger, text)
    await db.update("triggers", {"problem": text}, id=trigger["id"])
    trigger["problem"] = text


async def solved(db, trigger: dict) -> None:
    if trigger.get("problem") is not None:
        await db.update("triggers", {"problem": None}, id=trigger["id"])
        trigger["problem"] = None


def reason(e: Exception) -> str:
    """Google's error reason, else the exception type: never a token."""
    return e.reason if isinstance(e, GoogleError) else type(e).__name__
