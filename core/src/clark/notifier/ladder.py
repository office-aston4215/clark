"""The report ladder: a high report unread past its deadline is told by voice. One `step` per notifier
pass: results of the events already spoken, then the due reports into one `report_ladder` event under the voice gate,
or into a call (`call_ring`, then `calls.step`) when the gate is closed.
Every write is a filtered transition (a row changes only from the state the pass read), so a pass that changes
nothing writes nothing and the notifier never wakes itself."""

import logging
from datetime import datetime, timedelta

from clark.common.text import fenced, printable
from clark.kernel import voice_gate

log = logging.getLogger("clark.notifier")

LIVE = ["ringing", "waiting", "connected"]  # the states of a call that is not over

LADDER_TEXT = (
    "These high reports are unread past their deadline (oldest first). Tell the owner each one by voice "
    "in short, spoken-style [Conversation] sentences; the details stay in the chat.\n"
    "For a line that names an approval, read its summary, say what cannot be undone, ask yes or no, and call "
    "approval_decide only after a clear spoken answer.\n"
)
# the row holds it plain; `lines` fences the summary (D-EV)
APPROVAL_LINE = "Approval waiting: {agent} (approval {id}):\n{summary}"


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def lines(rows: list[dict]) -> str:
    """The reports as the event body lists them (for Core): an approval report's summary, an Agent's words, is
    fenced."""
    out = []
    for r in rows:
        body = printable(r["body"])
        if r["approval_id"]:
            head, _, summary = body.partition("\n")
            body = f"{head}\n{fenced('the request', summary)}"
        out.append(f"- {r['id']} ({r['created_at']}): {body}\n")
    return "".join(out)


async def deadline(db, now: datetime, ladder_seconds: int) -> tuple[list[dict], datetime | None]:
    """(the reports whose deadline passed, oldest first; the earliest future deadline of the rest). A report is
    waiting while it is unread, finished, high, and not in the middle of or past its ladder; one that announces an
    approval is due at once (the wait already passed on the approval)."""
    core = await db.core()
    rows = await db.select(
        "messages",
        order="created_at",
        is_null=("to_agent", "read_at", "ladder_result"),
        from_agent=core["id"],
        priority="high",
        streaming=False,
    )
    # A `calling` row whose call is no longer live waits again: `results` may set it just as the call ends, after
    # `call_finish` released the call's rows (no silent loss).
    live = {c["id"] for c in await db.select("calls", in_={"state": LIVE})}
    waiting = [
        r
        for r in rows
        if r["ladder_state"] in (None, "gate") or (r["ladder_state"] == "calling" and r["call_id"] not in live)
    ]
    wait = timedelta(seconds=ladder_seconds)
    due = [r for r in waiting if r["approval_id"] or _at(r["created_at"]) + wait <= now]
    later = [_at(r["created_at"]) + wait for r in waiting if r not in due]
    return due, min(later, default=None)


async def approvals(db, now: datetime, ladder_seconds: int) -> datetime | None:
    """Pending approvals on the ladder (D-EV): one high report from Core per approval still pending `ladder_seconds`
    after it was asked (the unique `approval_id` keeps it to one). An unread such report is marked read once its
    approval is decided by any path or its task closed, so it never climbs after the fact. Returns the earliest
    future approval deadline."""
    rows = await db.select("approvals", order="created_at", state="pending")
    closed = {
        t["id"]
        for t in await db.select("tasks", in_={"id": list({r["task_id"] for r in rows}), "state": ["done", "failed"]})
    }
    pending = [r for r in rows if r["task_id"] not in closed]
    live = {r["id"] for r in pending}
    for m in await db.select("messages", not_null=("approval_id",), is_null=("read_at",)):
        if m["approval_id"] not in live:
            await db.update("message_delivery", {"read_at": now.isoformat()}, message_id=m["id"], is_null=("read_at",))
    told = {m["approval_id"] for m in await db.select("messages", in_={"approval_id": list(live)})}
    wait = timedelta(seconds=ladder_seconds)
    waiting = [r for r in pending if r["id"] not in told]
    due = [r for r in waiting if _at(r["created_at"]) + wait <= now]
    if due:
        core = await db.core()
        slugs = {a["id"]: a["slug"] for a in await db.select("agents", in_={"id": [r["agent_id"] for r in due]})}
        for r in due:
            try:
                summary = printable(r["summary"], newlines=False)
                body = APPROVAL_LINE.format(agent=slugs[r["agent_id"]], summary=summary, id=r["id"])
                await db.insert(
                    "messages",
                    {
                        "from_agent": core["id"],
                        "to_agent": None,
                        "label": "report",
                        "priority": "high",
                        "body": body,
                        "approval_id": r["id"],
                    },
                )
            except Exception:  # one bad approval never holds back the others; the next pass retries it
                log.exception("the report of approval %s failed", r["id"])
    return min((_at(r["created_at"]) + wait for r in waiting if r not in due), default=None)


async def results(db, now: datetime, closed: set[str]) -> None:
    """What became of each spoken event, once its task is closed and no conversation is open (the owner may still be
    hearing it). Rows leave `speaking` only here. A report not heard on a call that is live again (a drop) goes back
    to that call (`calling`), and into `closed`: it rang at a closed gate, so the gate rule of `step` does not hold
    it."""
    rows = await db.select("messages", order="created_at", ladder_state="speaking")
    if not rows or await db.select("conversations", is_null=("closed_at",)):
        return
    core = await db.core()
    calls = {c["id"] for c in await db.select("calls", in_={"state": LIVE})}
    # A report on a call the owner hung up is cut, never tried again. `voice` ends such a call before
    # it closes the conversation, so this read already sees the end.
    told = list({r["call_id"] for r in rows if r["call_id"]})
    hung_up = {c["id"] for c in await db.select("calls", in_={"id": told}, ended_reason="owner")} if told else set()
    stamp = now.isoformat()
    for event_id in dict.fromkeys(r["ladder_event"] for r in rows):
        group = [r for r in rows if r["ladder_event"] == event_id]
        tasks = await db.select("tasks", origin_event_id=event_id) if event_id else []
        if not tasks or tasks[0]["state"] not in ("done", "failed"):
            continue  # still being told (a deleted event leaves its rows here: ponytail, only a later event frees them)
        spans = await db.select(
            "messages", from_agent=core["id"], label="conversation", ladder_event=event_id, streaming=False
        )
        # A span not marked `unheard` counts as heard only with evidence: the voice server marks spans around the
        # close, and places a report before its conversation opens. The evidence is a conversation that was open
        # when the span was written and is closed now.
        covers = (
            await db.select("conversations", gt={"closed_at": min(s["created_at"] for s in spans)}) if spans else []
        )

        def evident(s: dict, covers: list[dict] = covers) -> bool:
            # A report that opened its own conversation (`opened_by`) was written before that conversation's
            # `opened_at`.
            return (
                s["unheard"]
                or s["cut"]
                or any(
                    c["opened_by"] == s["id"] or _at(c["opened_at"]) <= _at(s["created_at"]) <= _at(c["closed_at"])
                    for c in covers
                )
            )

        if any(s["cut"] for s in spans):
            outcome = {"ladder_result": "cut"}
        elif any(s["unheard"] for s in spans):
            outcome = None
        elif spans and not all(evident(s) for s in spans):
            continue  # not known to be heard yet: a later pass (the voice server's mark, or its conversation row)
        elif spans:
            outcome = {"ladder_result": "heard", "read_at": stamp}
        elif not spans and tasks[0]["state"] == "done":
            outcome = {"ladder_result": "failed"}  # Core answered without a [Conversation] sentence (ruling 6)
        else:
            outcome = None  # unheard, or the task failed: back to the wait, one more try
        if outcome is None and group[0]["call_id"] in hung_up:
            outcome = {"ladder_result": "cut"}  # the owner hung up before hearing it all
        for r in group:
            values = {"laddered_at": r["laddered_at"] or stamp}
            again = "calling" if r["call_id"] in calls else "gate"  # next try: the call's redial, or `step`
            values |= outcome or {"ladder_state": again, "ladder_tries": r["ladder_tries"] + 1}
            await db.update("message_delivery", values, message_id=r["id"], ladder_state="speaking")
            if not outcome and again == "calling":
                closed.add(r["id"])


async def step(db, now: datetime, closed: set[str]) -> datetime | None:
    """One pass; the next deadline (None when no report or approval waits). `closed` is `system`'s set of report ids
    seen waiting at a closed gate: a report whose try failed (`ladder_tries > 0`) is tried again only after the gate
    was seen closed, then open ("when the gate next opens"). A restart empties the set: such a report may then be told
    once more with the gate open, one try per restart. ponytail: in memory, a table column if that ever matters."""
    await results(db, now, closed)
    seconds = await db.setting("notify.ladder_seconds")
    # Before `deadline`: a report whose approval was decided or whose task closed is marked read first, so it never
    # climbs in this pass; a report written now is told in this pass.
    asked = await approvals(db, now, seconds)
    due, next_at = await deadline(db, now, seconds)
    next_at = min((at for at in (next_at, asked) if at), default=None)
    (system,) = await db.select("system_state", id=1)
    if not due or system["emergency_stop"]:
        return next_at
    if not (await voice_gate.eligible(db, now))[0]:
        closed.update(r["id"] for r in due)
        if quiet := await voice_gate.quiet_until(db, now):
            return min(next_at or quiet, quiet)  # no call either: they wait for the morning
        await db.rpc("call_ring", p_ids=[r["id"] for r in due])  # they are `calling` now: not due again
        return next_at
    due = [r for r in due if not r["ladder_tries"] or r["id"] in closed]
    if not due:
        return next_at
    closed.difference_update(r["id"] for r in due)
    ids = [r["id"] for r in due]
    body = LADDER_TEXT + lines(due)
    key = f"report_ladder:{','.join(ids)}:{max(r['ladder_tries'] for r in due)}"
    core = await db.core()
    await db.rpc("ladder_speak", p_core=core["id"], p_ids=ids, p_body=body, p_key=key)
    return next_at
