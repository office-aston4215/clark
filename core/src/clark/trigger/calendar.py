"""Calendar triggers (D-AL, D-AM): Google posts a notification for a channel to `/hooks/calendar` through the tunnel;
`sync_trigger` then lists what changed since the trigger's sync token. Every created, changed or cancelled event
becomes one Clark event. `keep_channels` opens and renews the channels on every trigger change and every 30 s
safety read; the hourly check syncs every trigger as the safety net for a lost channel. Each trigger is
kept and synced by its own task (D-AV).

A calendar trigger's cursor: {channel_id, resource_id, token_sha256, expires_at, sync_token, synced_at,
upcoming: [{id, start, summary}]} (`upcoming`: only for a trigger with spec.before_minutes). Cursors
change only under the trigger's lock, and only the cursor column is written."""

import asyncio
import functools
import hashlib
import logging
import secrets
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from clark.kernel.events import reason, tell
from clark.kernel.google import GoogleError, path_segment
from clark.kernel.google import api_for as _api
from clark.trigger import events
from clark.trigger.events import store_cursor as _store

log = logging.getLogger("clark.trigger.calendar")

CALENDAR = "https://www.googleapis.com/calendar/v3"
RENEW_BEFORE = timedelta(days=1)  # a Calendar channel with less than this left is renewed
CHANNEL_PROBLEM = "The Calendar channel for "  # the start of keep_channels' own problem text
SYNC_PROBLEM = "Syncing the Calendar of "  # the start of sync_trigger's own problem text
PAGE = 2500  # the most events Google puts on one page (its default is 250)
GAP_TEXT = (
    "Calendar changes of {account} ({calendar}) between {since} and now could not be read: Google no "
    "longer keeps them. The trigger goes on from now."
)
CHANGES = ("created", "changed", "cancelled")  # what a sync finds; spec.on names those that fire (absent: all)
NO_CHANNEL = {"channel_id": None, "resource_id": None, "token_sha256": None, "expires_at": None}

_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # per trigger id
_rows = functools.partial(events.rows, kind="calendar")
_keeping: dict[str, asyncio.Task] = {}  # one task per trigger id: a pass skips one whose task still runs (D-AV)
_syncs = events.KeyWorker("syncing Calendar trigger")


def _events_url(row: dict) -> str:
    return f"{CALENDAR}/calendars/{path_segment(row['spec']['calendar'])}/events"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def _fresh(db, trigger_id: str) -> dict | None:
    """The row as it is now (read under the lock, so a cursor write never carries a stale token)."""
    rows = await db.select("triggers", id=trigger_id, enabled=True)
    return rows[0] if rows else None


async def _list(api, row: dict, **params) -> tuple[list[dict], str | None]:
    """Every page of events.list (deleted events included); returns the items and the last page's nextSyncToken, or
    None."""
    items, page = [], {}
    async for page in api.pages(_events_url(row), {**params, "showDeleted": "true", "maxResults": PAGE}):
        items += page.get("items") or []
    return items, page.get("nextSyncToken")


async def _token_now(api, row: dict) -> dict:
    """The cursor of the calendar as it is now: lists from now on (Google then issues a sync token without reading the
    whole calendar)."""
    started = datetime.now(UTC).isoformat()
    _, sync_token = await _list(api, row, timeMin=started.replace("+00:00", "Z"))
    if sync_token is None:  # Google issues no token with timeMin: list the whole calendar, as before
        _, sync_token = await _list(api, row)
    return {"sync_token": sync_token, "synced_at": started}


async def _baseline(db, api, row: dict) -> None:
    """Starts the trigger at the calendar as it is now and emits nothing."""
    await _store(db, row, **await _token_now(api, row))
    await _refresh_upcoming(db, api, row)


async def _refresh_upcoming(db, api, row: dict) -> None:
    """For a trigger with spec.before_minutes: stores the timed events starting before the longest lead time plus an
    hour (the hourly read renews them), for `fire_due`. All-day events never fire (a date has no start time) and
    cancelled ones, which `_list` asks for, are dropped."""
    leads = row["spec"].get("before_minutes")
    if not leads:
        return
    now = datetime.now(UTC)
    until = now + timedelta(minutes=max(leads), seconds=2 * events.CHECK_SECONDS)
    items, _ = await _list(
        api,
        row,
        singleEvents="true",
        orderBy="startTime",
        timeMin=now.isoformat().replace("+00:00", "Z"),
        timeMax=until.isoformat().replace("+00:00", "Z"),
    )
    upcoming = [
        {"id": i["id"], "start": i["start"]["dateTime"], "summary": i.get("summary") or "(no title)"}
        for i in items
        if i.get("status") != "cancelled" and (i.get("start") or {}).get("dateTime")
    ]
    await _store(db, row, upcoming=upcoming)


async def stop_channel(api, cursor: dict) -> None:
    """Stops the cursor's channel; a failure is logged only (the channel then lapses at its expiration and its
    notifications find no trigger)."""
    if not cursor.get("channel_id"):
        return
    try:
        await api.call(
            "POST",
            f"{CALENDAR}/channels/stop",
            json={"id": cursor["channel_id"], "resourceId": cursor["resource_id"]},
            idempotent=True,
            retry=False,
        )
    except Exception:  # logged only, see above
        log.exception("stopping Calendar channel %s failed", cursor["channel_id"])


async def _open_channel(db, api, row: dict) -> None:
    if not row["cursor"].get("sync_token"):  # the first channel: start at the calendar as it is now
        await _baseline(db, api, row)
    old = dict(row["cursor"])
    token = secrets.token_urlsafe(32)
    address = await db.setting("hooks.public_url") + "/calendar"
    channel = await api.call(
        "POST",
        f"{_events_url(row)}/watch",
        json={"id": str(uuid.uuid4()), "type": "web_hook", "address": address, "token": token},
        idempotent=True,
    )
    expires = datetime.fromtimestamp(int(channel["expiration"]) / 1000, UTC)
    new = {"channel_id": channel["id"], "resource_id": channel["resourceId"]}
    if not await _store(db, row, **new, token_sha256=_sha256(token), expires_at=expires.isoformat()):
        await stop_channel(api, new)  # reset meanwhile (D-AR): the next pass opens one from the reset cursor
        return
    await stop_channel(api, old)


async def keep_channels(db, api_for=_api, **where) -> None:
    """One pass: every enabled calendar trigger without a channel or a sync token, or with less than a day left, gets
    a new one; disabled triggers' channels are stopped. `where` narrows the rows (tests: one Agent's only). Each
    enabled trigger runs as its own task, started and not awaited, so one stalled connection holds up only its own
    trigger (D-AV). The pass ends by retrying the syncs that failed."""
    for row in await db.select("triggers", kind="calendar", enabled=False, **where):
        if row["cursor"].get("channel_id"):
            async with _locks[row["id"]]:
                await stop_channel(api_for(row["spec"]["account"]), row["cursor"])
                await _store(db, row, **NO_CHANNEL)
    cutoff = datetime.now(UTC) + RENEW_BEFORE
    await events.spawn(
        _keeping,
        dict.fromkeys(r["id"] for r in await _rows(db, **where)),
        lambda trigger_id: _keep(db, trigger_id, api_for, cutoff),
    )
    await _syncs.retry(_syncer(db, api_for))  # the 30 s safety read: a failed sync is retried here


async def _keep(db, trigger_id: str, api_for, cutoff: datetime) -> None:
    """Each failure is reported and retried by the next pass; nothing raises."""
    async with _locks[trigger_id]:
        try:
            row = await _fresh(db, trigger_id)
            # a lost permission is reported, a restored one cleared; an unpermitted trigger gets no channel
            if row is None or not await events.permitted(db, row):
                return
        except Exception:  # DB down: the next pass tries again
            log.exception("reading calendar trigger %s failed", trigger_id)
            return
        cursor = row["cursor"]
        try:
            # no sync token: new, or enabled again (D-AR); the listing then starts at the calendar as it is now
            if (
                not cursor.get("channel_id")
                or not cursor.get("sync_token")
                or datetime.fromisoformat(cursor["expires_at"]) < cutoff
            ):
                await _open_channel(db, api_for(row["spec"]["account"]), row)
        except Exception as e:  # noqa: BLE001 - any failure is reported to the superior, then retried
            log.warning("calendar channel for trigger %s failed: %s", row["id"], reason(e))
            text = (
                f"{CHANNEL_PROBLEM}{row['spec']['account']} ({row['spec']['calendar']}) failed "
                f"({reason(e)}); it is tried again every 30 s and on every change to a calendar "
                "trigger."
            )
            await events.report(db, [row], CHANNEL_PROBLEM, text)
            return
        await events.clear(db, [row], CHANNEL_PROBLEM)


def _who(person: dict) -> str:
    name, mail = person.get("displayName"), person.get("email")
    return f"{name} <{mail}>" if name and mail else name or mail or ""


def _when(point: dict) -> str:
    text = point.get("dateTime") or point.get("date") or ""
    return f"{text} ({point['timeZone']})" if point.get("timeZone") else text


def change_of(item: dict) -> str:
    if item.get("status") == "cancelled":
        return "cancelled"
    # ponytail: Google stamps a new event's created/updated a few ms apart; same second reads as created
    return "created" if item.get("created", "")[:19] == item.get("updated", "")[:19] else "changed"


def event_body(item: dict) -> str:
    """A Calendar event as event text: a title line, then its details and the whole description."""
    lines = [f"Calendar: {item.get('summary') or '(no title)'} ({change_of(item)})"]
    if item.get("status") == "cancelled":
        lines.append("Status: cancelled")
    for label, key in (("Start", "start"), ("End", "end")):
        if item.get(key):
            lines.append(f"{label}: {_when(item[key])}")
    if item.get("location"):
        lines.append(f"Location: {item['location']}")
    if item.get("organizer"):
        lines.append(f"Organizer: {_who(item['organizer'])}")
    if item.get("attendees"):
        lines.append(
            "Attendees: "
            + ", ".join(f"{_who(a)} ({a.get('responseStatus', 'needsAction')})" for a in item["attendees"])
        )
    return "\n".join(lines) + "\n\n" + (item.get("description") or "")


async def _emit(db, row: dict, item: dict) -> None:
    if change_of(item) not in row["spec"].get("on", CHANGES):
        return
    payload = {
        "account": row["spec"]["account"],
        "calendar": row["spec"]["calendar"],
        "event_id": item["id"],
        "status": item.get("status"),
        "updated": item.get("updated"),
    }
    dedup = f"{item['id']}:{item.get('updated') or item.get('status')}"  # a deleted event may carry only its id
    await events.emit(db, row, dedup=dedup, body=event_body(item), payload=payload)


async def sync_trigger(db, trigger: dict, api_for=_api) -> None:
    """Emits every event changed since the trigger's sync token and stores the new token. When Google has dropped
    the token (410), everything is listed again and only events updated after the last sync are emitted. A failure
    is reported to the superior once per run of failures and raised; the sync token has not moved, so the next sync
    resumes."""
    async with _locks[trigger["id"]]:
        row = await _fresh(db, trigger["id"])
        if row is None:
            return
        try:
            await _sync(db, api_for(row["spec"]["account"]), row)
        except Exception as e:
            text = (
                f"{SYNC_PROBLEM}{row['spec']['account']} ({row['spec']['calendar']}) failed "
                f"({reason(e)}); it is synced again on the next push, every 30 s and every hour."
            )
            await events.report(db, [row], SYNC_PROBLEM, text)
            raise
        await events.clear(db, [row], SYNC_PROBLEM)


async def _sync(db, api, row: dict) -> None:
    synced_at = datetime.now(UTC).isoformat()
    token = row["cursor"].get("sync_token")
    if not token:  # never synced: start at the calendar as it is now
        await _baseline(db, api, row)
        return
    try:
        items, sync_token = await _list(api, row, syncToken=token)
    except GoogleError as e:
        if e.status != 410:
            raise
        since = row["cursor"]["synced_at"]
        changed = {"updatedMin": since.replace("+00:00", "Z")}
        try:  # Google dropped the token: what changed since the last sync, deletions included
            items, sync_token = await _list(api, row, **changed)
            if sync_token is None:  # a token first, then the changes: one made in between is in both, never in neither
                now = await _token_now(api, row)
                sync_token, synced_at = now["sync_token"], now["synced_at"]
                items, _ = await _list(api, row, **changed)
        except GoogleError as e2:
            if e2.status != 410:
                raise
            await _baseline(db, api, row)  # updatedMinTooLongAgo: the gap cannot be read; go on from now
            await tell(
                db, row, GAP_TEXT.format(account=row["spec"]["account"], calendar=row["spec"]["calendar"], since=since)
            )
            return
    for item in items:
        await _emit(db, row, item)
    await _store(db, row, sync_token=sync_token, synced_at=synced_at)
    await _refresh_upcoming(db, api, row)


async def on_notification(db, headers: dict[str, str], api_for=_api) -> int:
    """A Google push to `/hooks/calendar` (header names in lower case). 404 unless the channel's token matches."""
    channel_id, token = headers.get("x-goog-channel-id"), headers.get("x-goog-channel-token")
    if not channel_id or not token:
        return 404
    rows = [r for r in await _rows(db) if r["cursor"].get("channel_id") == channel_id]
    if not rows or not secrets.compare_digest(_sha256(token), rows[0]["cursor"].get("token_sha256") or ""):
        return 404
    if headers.get("x-goog-resource-state") != "sync":  # sync only announces a new channel
        # the sync runs outside this request: Google's push waits only a short while
        await wake(db, [rows[0]["id"]], api_for)
    return 200


async def wake(db, trigger_ids, api_for=_api) -> None:
    """Syncs the triggers, each in its own task (a push during a sync syncs once more after it). Runs on the process
    loop. A failed sync (reported by `sync_trigger`) is retried by the next `keep_channels` pass."""
    await _syncs.wake(trigger_ids, _syncer(db, api_for))


def _syncer(db, api_for):
    return lambda trigger_id: sync_trigger(db, {"id": trigger_id}, api_for)


async def _sync_all(db) -> None:
    await wake(db, [row["id"] for row in await _rows(db)])


async def checks(db) -> None:
    """`keep_channels` on every change to a calendar trigger and every 30 s; every trigger is synced every hour."""
    await events.checks(db, "calendar", keep_channels, _sync_all)
