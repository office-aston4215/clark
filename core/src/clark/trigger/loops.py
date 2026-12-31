"""The trigger loops of the `system` process: each trigger kind is one loop that turns its triggers into events."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from clark.kernel.db import Db
from clark.kernel.google import GoogleApi
from clark.kernel.live import wake_loop
from clark.kernel.proc import core_error
from clark.protocol.contracts import HANDHELD
from clark.trigger import calendar, events, files, gmail, hooks, schedule

log = logging.getLogger("clark.trigger")


async def tick(db: Db, now: datetime, **where) -> datetime | None:
    """Emits every enabled schedule's due slots, then stores its cursor (a crash between the two re-emits the same
    dedup key: nothing twice). Returns the earliest next slot. `where` narrows the rows (tests: one Agent's only)."""
    earliest = None
    for row in await db.select("triggers", order="created_at", kind="schedule", enabled=True, **where):
        try:
            cursor = row["cursor"] or ({} if "at" in row["spec"] else {"last_slot": row["created_at"]})
            slots, cursor = schedule.due(row["spec"], cursor, now)
            if slots:
                await events.emit(
                    db,
                    row,
                    dedup=slots[-1].isoformat(),
                    body=schedule.body(row["id"], slots),
                    payload={"slots": [s.isoformat() for s in slots]},
                )
            if cursor != row["cursor"]:  # compare-and-set: never over a reset by a re-enable meanwhile (D-AR)
                await db.update("triggers", {"cursor": cursor}, id=row["id"], cursor=row["cursor"])
            nxt = schedule.next_slot(row["spec"], cursor)
        except Exception:  # one bad row must not stop the others; the next wake tries it again
            log.exception("schedule %s failed", row["id"])
            continue
        if nxt is not None and (earliest is None or nxt < earliest):
            earliest = nxt
    return earliest


async def schedules(db: Db) -> None:
    """Runs `tick` on every change to a schedule (and on the safety read) and when the earliest slot comes."""
    await wake_loop(
        db, [("triggers", "kind=eq.schedule", None)], lambda: tick(db, datetime.now(UTC)), "reading the schedules"
    )


async def fire_due(db: Db, now: datetime, fired: set[str], **where) -> datetime | None:
    """Emits a `calendar.upcoming` event for every stored event whose lead time (spec.before_minutes) has come and
    that has not started; `fired` holds the keys already emitted by this process (the dedup key covers a restart).
    A moved event has a new start, so a new key; one that started never fires late. Returns the earliest lead time
    still ahead. `where` narrows the rows (tests: one Agent's only)."""
    earliest = None
    live: set[str] = set()
    for row in await events.rows(db, kind="calendar", **where):
        try:
            for item in row["cursor"].get("upcoming", []):
                start = datetime.fromisoformat(item["start"])
                for lead in row["spec"].get("before_minutes", []):
                    due = start - timedelta(minutes=lead)
                    dedup = f"upcoming:{item['id']}:{item['start']}:{lead}"
                    key = f"{row['id']}:{dedup}"
                    live.add(key)
                    if due > now:
                        earliest = due if earliest is None or due < earliest else earliest
                    elif now < start:
                        if key in fired:
                            continue
                        sent = await events.emit(
                            db,
                            row,
                            source="calendar.upcoming",
                            dedup=dedup,
                            body=f"Upcoming in {lead} min: {item['summary']}\nStart: {item['start']}",
                            payload={
                                "account": row["spec"]["account"],
                                "calendar": row["spec"]["calendar"],
                                "event_id": item["id"],
                                "start": item["start"],
                                "lead_minutes": lead,
                            },
                        )
                        if sent:  # None: a duplicate, or not deliverable now (permission, disabled): tried again
                            fired.add(key)
        except Exception:  # one bad row must not stop the others; the next wake tries it again
            log.exception("calendar upcoming of %s failed", row["id"])
    fired &= live  # drops the keys of events no longer stored (started, moved, cancelled)
    return earliest


async def upcoming(db: Db) -> None:
    """Runs `fire_due` on every change to a calendar trigger (a sync that stores new events is one), on the safety read
    and when the earliest lead time comes."""
    fired: set[str] = set()
    await wake_loop(
        db,
        [("triggers", "kind=eq.calendar", None)],
        lambda: fire_due(db, datetime.now(UTC), fired),
        "reading the upcoming events",
    )


async def phones(db: Db, **where) -> None:
    """Reports every enabled notification trigger whose Agent has no phone or watch left (removed, or taken from its
    permissions), and clears that when it has one again. Its events are written by `device_accept` when a phone sends
    a notification: with no phone nothing ever runs that could report it. `where` narrows the rows (tests)."""
    rows = await events.rows(db, kind="notification", **where)
    if not rows:
        return
    there = {d["id"] for d in await db.select("devices", columns="id", in_={"platform": list(HANDHELD)})}
    for row in rows:
        try:
            await events.device_permitted(db, row, there)
        except Exception:  # one bad row must not stop the others; the next wake tries it again
            log.exception("checking the phone of trigger %s failed", row["id"])


async def notifications(db: Db) -> None:
    """Runs `phones` on every change to a notification trigger; a removed phone is seen on the safety read."""
    await wake_loop(
        db, [("triggers", "kind=eq.notification", None)], lambda: phones(db), "checking the notification triggers"
    )


async def run(db: Db) -> None:
    GoogleApi.report = lambda text: core_error(db, text)  # a lasting Google failure reaches Core once
    async with asyncio.TaskGroup() as tg:
        tg.create_task(schedules(db))
        tg.create_task(gmail.pulling(db))
        tg.create_task(gmail.checks(db))
        tg.create_task(hooks.listening(db))
        tg.create_task(calendar.checks(db))
        tg.create_task(upcoming(db))
        tg.create_task(files.watching(db))
        tg.create_task(notifications(db))
