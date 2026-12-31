import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from clark.kernel import google
from clark.trigger import calendar, events, store
from clark.trigger import loops as trigger_main
from clark.trigger.calendar import event_body

EMAIL = f"t-{uuid.uuid4().hex[:8]}@example.com"
CLIENT = json.dumps({"client_id": "cid", "client_secret": "csecret"})
EVENTS = "/calendar/v3/calendars/primary/events"
db_test = pytest.mark.db


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class Calendar:
    """A fake primary calendar behind httpx.MockTransport; it records the calls."""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.changes: list[str] = []  # event ids in change order; a sync token is an index into it
        self.calls: list[str] = []
        self.watches: list[dict] = []
        self.stops: list[dict] = []
        self.gone = False  # a sync token answers 410
        self.expires_in = timedelta(days=7)
        self.order: list[str] | None = None  # shared with a db.update recorder
        self.token_error = None
        self.updated_gone = False  # an updatedMin listing answers 410 (updatedMinTooLongAgo)
        self.queries: list[dict] = []
        self.upcoming: list[dict] = []  # what a singleEvents listing returns
        self.stop_refused = False  # channels/stop answers 429

    def change(self, event_id: str, summary: str, *, updated: str | None = None, **fields) -> None:
        stamp = updated or now()
        item = self.items.get(event_id) or {"id": event_id, "created": stamp, "status": "confirmed"}
        self.items[event_id] = {**item, "summary": summary, "updated": stamp, **fields}
        self.changes.append(event_id)

    def handle(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/token":
            if self.token_error:
                return httpx.Response(400, json={"error": self.token_error})
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        q = parse_qs(req.url.query.decode())
        self.calls.append(f"{req.method} {req.url.path}")
        if req.url.path == f"{EVENTS}/watch":
            body = json.loads(req.content)
            assert body["type"] == "web_hook" and "expiration" not in body
            self.watches.append(body)
            ms = int((datetime.now(UTC) + self.expires_in).timestamp() * 1000)
            return httpx.Response(
                200,
                json={
                    "kind": "api#channel",
                    "id": body["id"],
                    "resourceId": f"r-{len(self.watches)}",
                    "expiration": str(ms),
                },
            )
        if req.url.path == "/calendar/v3/channels/stop":
            body = json.loads(req.content)
            self.stops.append(body)
            if self.stop_refused:
                return httpx.Response(429, json={"error": {"code": 429}})
            if self.order is not None:
                self.order.append(f"stop {body['id']}")
            return httpx.Response(204)
        assert req.url.path == EVENTS and q["showDeleted"] == ["true"]
        self.queries.append(q)
        if "singleEvents" in q:
            return httpx.Response(200, json={"items": self.upcoming, "nextSyncToken": "0"})
        if "timeMin" in q:  # from now on: nothing yet, but a sync token
            return httpx.Response(200, json={"items": [], "nextSyncToken": str(len(self.changes))})
        if "updatedMin" in q:
            if self.updated_gone:
                return httpx.Response(
                    410, json={"error": {"code": 410, "errors": [{"reason": "updatedMinTooLongAgo"}]}}
                )
            since = datetime.fromisoformat(q["updatedMin"][0])
            ids = dict.fromkeys(i for i in self.changes if datetime.fromisoformat(self.items[i]["updated"]) >= since)
        elif "syncToken" in q:
            if self.gone:
                return httpx.Response(410, json={"error": {"code": 410, "errors": [{"reason": "fullSyncRequired"}]}})
            ids = dict.fromkeys(self.changes[int(q["syncToken"][0]) :])
        else:
            ids = dict.fromkeys(self.items)
        items = [self.items[i] for i in ids]
        at = int(q.get("pageToken", ["0"])[0])  # two items per page, so paging is exercised
        body = {"items": items[at : at + 2]}
        if at + 2 < len(items):
            body["nextPageToken"] = str(at + 2)
        else:
            body["nextSyncToken"] = str(len(self.changes))
        return httpx.Response(200, json=body)


@pytest.fixture
def cal(monkeypatch):
    vault = {"google.oauth_client": CLIENT, f"google:{EMAIL}": json.dumps({"refresh_token": "rt"})}
    monkeypatch.setattr(google.keyring, "get_password", lambda s, n: vault.get(n))
    monkeypatch.setattr(google.keyring, "set_password", lambda s, n, v: vault.__setitem__(n, v))
    monkeypatch.setattr(google.keyring, "delete_password", lambda s, n: vault.pop(n, None))
    box = Calendar()
    box.api_for = lambda email: google.GoogleApi(email, httpx.MockTransport(box.handle))
    return box


@pytest.fixture
async def agent(db):
    tag = uuid.uuid4().hex[:8]
    row = await db.insert(
        "agents", {"slug": f"t-cal-{tag}", "name": "c", "enabled": False, "permissions": {"google_accounts": [EMAIL]}}
    )
    yield row
    await db.delete("agents", id=row["id"])  # cascades to its triggers, events and messages


async def trigger(db, agent, box) -> tuple[dict, str]:
    """A calendar trigger with its first channel; returns the row and the channel's token."""
    row = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "calendar", "spec": {"account": EMAIL, "calendar": "primary"}}
    )
    await keep(db, box.api_for, agent_id=agent["id"])
    (row,) = await db.select("triggers", id=row["id"])
    return row, box.watches[-1]["token"]


async def settle() -> None:
    await asyncio.gather(*calendar._keeping.values(), *calendar._syncs.tasks.values())


async def keep(db, api_for, **where) -> None:
    """One keep_channels pass, then the tasks it started."""
    await calendar.keep_channels(db, api_for, **where)
    await settle()


async def notify(db, cal, headers) -> int:
    """A push, then the sync it wakes."""
    status = await calendar.on_notification(db, headers, cal.api_for)
    await settle()
    return status


def push(row, token, state="exists") -> dict[str, str]:
    return {
        "x-goog-channel-id": row["cursor"]["channel_id"],
        "x-goog-channel-token": token,
        "x-goog-resource-state": state,
        "x-goog-resource-id": row["cursor"]["resource_id"],
    }


async def emitted(db, row) -> list[str]:
    return sorted(e["payload"]["event_id"] for e in await db.select("events", trigger_id=row["id"]))


@db_test
async def test_wrong_channel_token_404_no_event(db, agent, cal):
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    assert await notify(db, cal, push(row, "wrong")) == 404
    assert await notify(db, cal, {**push(row, token), "x-goog-channel-id": "other"}) == 404
    assert await emitted(db, row) == []
    assert cal.watches[0]["address"] == await db.setting("hooks.public_url") + "/calendar"
    assert token not in json.dumps(row["cursor"])  # only its hash is stored


@db_test
async def test_sync_message_emits_nothing(db, agent, cal):
    cal.change("old", "Before the trigger")
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.calls.clear()
    assert await notify(db, cal, push(row, token, "sync")) == 200
    assert cal.calls == [] and await emitted(db, row) == []


@db_test
async def test_change_becomes_one_event(db, agent, cal):
    cal.change("old", "Before the trigger")
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup", location="Room 1", start={"dateTime": "2026-12-10T09:00:00+09:00"})
    assert await notify(db, cal, push(row, token)) == 200
    assert await notify(db, cal, push(row, token)) == 200
    (event,) = await db.select("events", trigger_id=row["id"])
    assert event["body"].startswith("Calendar: Standup (created)\nStart: 2026-12-10T09:00:00+09:00\nLocation: Room 1")
    assert event["dedup_key"] == f"calendar:{row['id']}:e1:{cal.items['e1']['updated']}"
    (row,) = await db.select("triggers", id=row["id"])
    assert row["cursor"]["sync_token"] == str(len(cal.changes))


@db_test
async def test_410_resync_emits_only_recent(db, agent, cal):
    cal.change("old", "Long ago", updated="2026-01-01T00:00:00Z")
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.change("e2", "Review")
    cal.change("e2", "Review", status="cancelled")
    cal.gone = True
    assert await notify(db, cal, push(row, token)) == 200
    assert await emitted(db, row) == ["e1", "e2"]
    cancelled = [e for e in await db.select("events", trigger_id=row["id"]) if e["payload"]["event_id"] == "e2"]
    assert cancelled[0]["body"].startswith("Calendar: Review (cancelled)\nStatus: cancelled")
    (after,) = await db.select("triggers", id=row["id"])
    assert after["cursor"]["sync_token"] == str(len(cal.changes))
    assert after["cursor"]["synced_at"] > row["cursor"]["synced_at"]


@db_test
async def test_channel_renewed_with_less_than_a_day(db, agent, cal):
    row, _ = await trigger(db, agent, cal)
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert len(cal.watches) == 1
    soon = (datetime.now(UTC) + timedelta(hours=23)).isoformat()
    await db.update("triggers", {"cursor": {**row["cursor"], "expires_at": soon}}, id=row["id"])
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert len(cal.watches) == 2
    (after,) = await db.select("triggers", id=row["id"])
    assert after["cursor"]["channel_id"] == cal.watches[1]["id"] != row["cursor"]["channel_id"]
    assert after["cursor"]["sync_token"] == row["cursor"]["sync_token"]  # only the first channel lists everything


@db_test
async def test_old_channel_stopped_after_new_stored(db, agent, cal, monkeypatch):
    row, _ = await trigger(db, agent, cal)
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    await db.update("triggers", {"cursor": {**row["cursor"], "expires_at": soon}}, id=row["id"])
    cal.order = []
    rpc = db.rpc

    async def recorded(name, **args):
        if name == "trigger_cursor_store":
            cal.order.append(f"store {args['p_new']['channel_id']}")
        return await rpc(name, **args)

    monkeypatch.setattr(db, "rpc", recorded)
    await keep(db, cal.api_for, agent_id=agent["id"])
    new = cal.watches[1]["id"]
    assert cal.order == [f"store {new}", f"stop {row['cursor']['channel_id']}"]
    assert cal.stops == [{"id": row["cursor"]["channel_id"], "resourceId": "r-1"}]


@db_test
async def test_disabled_or_removed_trigger_channel_stopped(db, agent, cal):
    first, _ = await trigger(db, agent, cal)
    second, _ = await trigger(db, agent, cal)
    await db.update("triggers", {"enabled": False}, id=first["id"])
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert [s["id"] for s in cal.stops] == [first["cursor"]["channel_id"]]
    assert (await db.select("triggers", id=first["id"]))[0]["cursor"]["channel_id"] is None
    await store.remove(db, second["id"], cal.api_for)
    assert [s["id"] for s in cal.stops] == [first["cursor"]["channel_id"], second["cursor"]["channel_id"]]


@db_test
async def test_reenabled_trigger_skips_changes_of_the_disabled_period(db, agent, cal):
    """D-AR: `stopped` was disabled long enough for its channel to be stopped; `toggled` was enabled again before
    that pass, so its old channel is still open. Neither emits a change from the disabled period."""
    stopped, _ = await trigger(db, agent, cal)
    toggled, _ = await trigger(db, agent, cal)
    await db.update("triggers", {"enabled": False}, id=stopped["id"])
    await keep(db, cal.api_for, agent_id=agent["id"])
    await db.update("triggers", {"enabled": False}, id=toggled["id"])
    cal.change("while", "Changed while disabled")
    for row in (stopped, toggled):
        await db.update("triggers", {"enabled": True}, id=row["id"])
    await keep(db, cal.api_for, agent_id=agent["id"])  # the pass the enable wakes
    assert [s["id"] for s in cal.stops] == [stopped["cursor"]["channel_id"], toggled["cursor"]["channel_id"]]
    assert len(cal.watches) == 4  # each gets a new channel, starting at the calendar as it is now
    cal.change("after", "Changed after the enable")
    for row in (stopped, toggled):
        (row,) = await db.select("triggers", id=row["id"])
        token = next(w["token"] for w in cal.watches if w["id"] == row["cursor"]["channel_id"])
        assert await notify(db, cal, push(row, token)) == 200
        assert await emitted(db, row) == ["after"]


@db_test
async def test_sync_in_flight_does_not_write_over_a_reenable(db, agent, cal):
    """D-AR: the trigger is disabled and enabled again while its sync is in flight; the sync's cursor write is
    skipped, so the reset (no sync token) stands and the next channel pass starts from the calendar as it is now."""
    row, _ = await trigger(db, agent, cal)
    cal.change("e1", "Standup")

    async def toggling(req: httpx.Request) -> httpx.Response:
        if "syncToken" in req.url.query.decode():
            await db.update("triggers", {"enabled": False}, id=row["id"])
            await db.update("triggers", {"enabled": True}, id=row["id"])
        return cal.handle(req)

    await calendar.sync_trigger(db, row, lambda email: google.GoogleApi(email, httpx.MockTransport(toggling)))
    (after,) = await db.select("triggers", id=row["id"])
    assert "sync_token" not in after["cursor"] and after["cursor"]["channel_id"] == row["cursor"]["channel_id"]


async def errors(db, agent) -> list[dict]:
    core = await db.core()
    return await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")


@db_test
async def test_invalid_grant_on_sync_reported_once(db, agent, cal):
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.token_error = "invalid_grant"
    for _ in range(2):
        assert await notify(db, cal, push(row, token)) == 200  # the push is answered; the sync fails on its own
        assert row["id"] in calendar._syncs.failed  # and is retried by the next pass
    (error,) = await errors(db, agent)
    assert calendar.SYNC_PROBLEM in error["body"] and "invalid_grant" in error["body"]
    cal.token_error = None
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert calendar._syncs.failed == set() and await emitted(db, row) == ["e1"]
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


@db_test
async def test_permission_lost_and_restored_by_channel_pass(db, agent, cal):
    row, _ = await trigger(db, agent, cal)
    await db.update("agents", {"permissions": {}}, id=agent["id"])
    for _ in range(2):
        await keep(db, cal.api_for, agent_id=agent["id"])
    assert len(await errors(db, agent)) == 1
    (after,) = await db.select("triggers", id=row["id"])
    assert after["problem"].startswith(events.PERMISSION_PROBLEM + EMAIL)
    await db.update("agents", {"permissions": {"google_accounts": [EMAIL]}}, id=agent["id"])
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


def test_event_body_lists_people_and_description():
    item = {
        "id": "e1",
        "status": "confirmed",
        "summary": "Plan",
        "created": "2026-12-01T00:00:00.000Z",
        "updated": "2026-12-02T00:00:00.000Z",
        "start": {"date": "2026-12-10"},
        "end": {"date": "2026-12-11"},
        "organizer": {"email": "ann@example.com", "displayName": "Ann"},
        "attendees": [{"email": "bo@example.com", "responseStatus": "accepted"}],
        "description": "Agenda\nline 2",
    }
    assert event_body(item) == (
        "Calendar: Plan (changed)\nStart: 2026-12-10\nEnd: 2026-12-11\nOrganizer: Ann <ann@example.com>\n"
        "Attendees: bo@example.com (accepted)\n\nAgenda\nline 2"
    )


def timed(query: dict, name: str) -> datetime:
    return datetime.fromisoformat(query[name][0])


@db_test
async def test_new_baseline_lists_from_now(db, agent, cal):
    cal.change("old", "Before the trigger")
    await trigger(db, agent, cal)
    (query,) = cal.queries
    assert abs((datetime.now(UTC) - timed(query, "timeMin")).total_seconds()) < 5
    assert query["showDeleted"] == ["true"] and "syncToken" not in query


@db_test
async def test_410_lists_with_updated_min(db, agent, cal):
    cal.change("old", "Long ago", updated="2026-01-01T00:00:00Z")
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.gone = True
    cal.queries.clear()
    assert await notify(db, cal, push(row, token)) == 200
    gone, listed = cal.queries
    assert "syncToken" in gone and timed(listed, "updatedMin") == datetime.fromisoformat(row["cursor"]["synced_at"])
    assert listed["showDeleted"] == ["true"] and await emitted(db, row) == ["e1"]


@db_test
async def test_updated_min_too_old_starts_from_now_and_tells_core_once(db, agent, cal):
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.gone = cal.updated_gone = True
    assert await notify(db, cal, push(row, token)) == 200
    (error,) = await errors(db, agent)
    assert "between " + row["cursor"]["synced_at"] + " and now could not be read" in error["body"]
    assert EMAIL in error["body"] and "(primary)" in error["body"]
    (after,) = await db.select("triggers", id=row["id"])
    assert after["cursor"]["sync_token"] == str(len(cal.changes)) and await emitted(db, row) == []
    cal.gone = False
    cal.change("e2", "Review")
    assert await notify(db, cal, push(after, token)) == 200
    assert len(await errors(db, agent)) == 1 and await emitted(db, row) == ["e2"]


@db_test
async def test_push_answers_200_without_calling_google(db, agent, cal):
    row, token = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.calls.clear()
    async with asyncio.timeout(1):
        assert await calendar.on_notification(db, push(row, token), cal.api_for) == 200
    assert cal.calls == [] and row["id"] in calendar._syncs.tasks  # the sync runs after the answer
    await settle()
    assert await emitted(db, row) == ["e1"]


@db_test
async def test_woken_trigger_synced(db, agent, cal):
    row, _ = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    await calendar.wake(db, [row["id"]], cal.api_for)
    await settle()
    assert await emitted(db, row) == ["e1"]


@db_test
async def test_failed_woken_sync_retried_by_next_pass(db, agent, cal):
    row, _ = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    cal.token_error = "invalid_grant"
    await calendar.wake(db, [row["id"]], cal.api_for)
    await settle()
    assert await emitted(db, row) == [] and row["id"] in calendar._syncs.failed
    cal.token_error = None
    await keep(db, cal.api_for, agent_id=agent["id"])
    assert await emitted(db, row) == ["e1"]


async def until(check, seconds=5):
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.01)


@db_test
async def test_push_during_a_running_sync_gets_one_follow_up(db, agent, cal):
    row, _ = await trigger(db, agent, cal)
    cal.change("e1", "Standup")
    gate, calls = asyncio.Event(), []

    async def blocking(req: httpx.Request) -> httpx.Response:
        response = cal.handle(req)  # answered from the calendar as it is now, then held back
        if "syncToken" in req.url.query.decode():
            calls.append(1)
            if len(calls) == 1:
                await gate.wait()
        return response

    def api_for(email):
        return google.GoogleApi(email, httpx.MockTransport(blocking))

    try:
        await calendar.wake(db, [row["id"]], api_for)

        async def started() -> bool:
            return len(calls) == 1

        await until(started)
        cal.change("e2", "Review")
        await calendar.wake(db, [row["id"]], api_for)  # the first sync may have listed before e2
        await asyncio.sleep(0.1)
        gate.set()

        async def done() -> bool:
            return await emitted(db, row) == ["e1", "e2"]

        await until(done)
        await asyncio.sleep(0.1)
        assert len(calls) == 2 and calendar._syncs.woken == set()  # exactly one follow-up
    finally:
        gate.set()
        await settle()


LEADS = [10, 60]


def ahead(minutes: float, **fields) -> dict:
    """A timed event starting `minutes` from now."""
    start = (datetime.now(UTC) + timedelta(minutes=minutes)).replace(microsecond=0)
    return {
        "id": fields.pop("id", "u1"),
        "summary": "Demo",
        "status": "confirmed",
        "start": {"dateTime": start.isoformat()},
        **fields,
    }


async def upcoming_trigger(db, agent, box, leads=LEADS) -> dict:
    row = await db.insert(
        "triggers",
        {
            "agent_id": agent["id"],
            "kind": "calendar",
            "spec": {"account": EMAIL, "calendar": "primary", "before_minutes": leads},
        },
    )
    await keep(db, box.api_for, agent_id=agent["id"])
    return (await db.select("triggers", id=row["id"]))[0]


async def upcoming_events(db, row) -> list[dict]:
    return [e for e in await db.select("events", trigger_id=row["id"]) if e["source"] == "calendar.upcoming"]


@db_test
async def test_upcoming_fires_once_per_lead(db, agent, cal):
    cal.upcoming = [ahead(30)]
    row = await upcoming_trigger(db, agent, cal)
    first = row["cursor"]["upcoming"][0]["start"]
    start = datetime.fromisoformat(first)
    fired: set[str] = set()
    nxt = await trigger_main.fire_due(db, datetime.now(UTC), fired, agent_id=agent["id"])
    (event,) = await upcoming_events(db, row)
    assert event["payload"]["lead_minutes"] == 60 and event["body"] == f"Upcoming in 60 min: Demo\nStart: {first}"
    assert event["dedup_key"] == f"calendar:{row['id']}:upcoming:u1:{first}:60"
    assert nxt == start - timedelta(minutes=10)
    await trigger_main.fire_due(db, start - timedelta(minutes=10), fired, agent_id=agent["id"])
    assert sorted(e["payload"]["lead_minutes"] for e in await upcoming_events(db, row)) == [10, 60]
    assert await trigger_main.fire_due(db, start - timedelta(minutes=9), fired, agent_id=agent["id"]) is None
    await trigger_main.fire_due(db, start - timedelta(minutes=9), set(), agent_id=agent["id"])  # fresh set: dedup
    assert len(await upcoming_events(db, row)) == 2


@db_test
async def test_moved_event_fires_again_for_new_time(db, agent, cal):
    cal.upcoming = [ahead(30)]
    row = await upcoming_trigger(db, agent, cal, [10])
    start = datetime.fromisoformat(row["cursor"]["upcoming"][0]["start"])
    fired: set[str] = set()
    await trigger_main.fire_due(db, start - timedelta(minutes=5), fired, agent_id=agent["id"])
    cal.upcoming = [ahead(45)]
    await calendar.sync_trigger(db, row, cal.api_for)
    (row,) = await db.select("triggers", id=row["id"])
    moved = datetime.fromisoformat(row["cursor"]["upcoming"][0]["start"])
    assert moved != start
    await trigger_main.fire_due(db, moved - timedelta(minutes=5), fired, agent_id=agent["id"])
    assert len(await upcoming_events(db, row)) == 2


@db_test
async def test_started_event_never_fires_late(db, agent, cal):
    cal.upcoming = [ahead(30)]
    row = await upcoming_trigger(db, agent, cal)
    start = datetime.fromisoformat(row["cursor"]["upcoming"][0]["start"])
    assert await trigger_main.fire_due(db, start + timedelta(minutes=1), set(), agent_id=agent["id"]) is None
    assert await upcoming_events(db, row) == []


@db_test
async def test_all_day_event_never_fires(db, agent, cal):
    cal.upcoming = [{"id": "d1", "summary": "Holiday", "status": "confirmed", "start": {"date": "2026-12-25"}}]
    row = await upcoming_trigger(db, agent, cal)
    assert row["cursor"]["upcoming"] == []


@db_test
async def test_cancelled_event_never_fires(db, agent, cal):
    cal.upcoming = [ahead(30, status="cancelled")]
    row = await upcoming_trigger(db, agent, cal)
    assert row["cursor"]["upcoming"] == []


@db_test
async def test_refresh_window_params(db, agent, cal):
    await upcoming_trigger(db, agent, cal)
    query = next(q for q in cal.queries if "singleEvents" in q)
    now = datetime.now(UTC)
    assert query["singleEvents"] == ["true"] and query["orderBy"] == ["startTime"]
    assert abs((now - timed(query, "timeMin")).total_seconds()) < 5
    assert abs((timed(query, "timeMax") - now).total_seconds() - (60 * 60 + 2 * events.CHECK_SECONDS)) < 5


@db_test
async def test_refused_stops_do_not_stall_the_pass_or_hang_removal(db, agent, cal):
    """A best-effort stop is not retried (I3): the pass still opens the enabled trigger's channel, and removing
    a trigger returns."""
    first, _ = await trigger(db, agent, cal)
    removed, _ = await trigger(db, agent, cal)
    await db.update("triggers", {"enabled": False}, id=first["id"])
    cal.stop_refused = True
    second = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "calendar", "spec": {"account": EMAIL, "calendar": "primary"}}
    )
    await asyncio.wait_for(keep(db, cal.api_for, agent_id=agent["id"]), 10)
    assert (await db.select("triggers", id=second["id"]))[0]["cursor"].get("channel_id")
    await asyncio.wait_for(store.remove(db, removed["id"], cal.api_for), 10)


async def test_a_change_during_a_resync_is_not_lost(cal, monkeypatch):
    """Google dropped the sync token and gives none with updatedMin or timeMin: a change made after the changes were
    listed and before the new token is still emitted."""
    row = {
        "id": "t1",
        "kind": "calendar",
        "spec": {"account": EMAIL, "calendar": "primary"},
        "cursor": {"sync_token": "0", "synced_at": now()},
    }
    cal.change("e1", "Standup")
    cal.gone, sent = True, []

    def handle(req):
        response = cal.handle(req)
        if "updatedMin" in req.url.query.decode() and "e2" not in cal.items:
            cal.change("e2", "Review")  # right after Google answered
        if "updatedMin" in req.url.query.decode() or "timeMin" in req.url.query.decode():
            return httpx.Response(200, json={k: v for k, v in response.json().items() if k != "nextSyncToken"})
        return response

    async def emit(db, row, *, dedup, body, payload):
        sent.append(payload["event_id"])

    async def store(db, row, **changes):
        row["cursor"] |= changes
        return True

    monkeypatch.setattr(events, "emit", emit)
    monkeypatch.setattr(calendar, "_store", store)
    await calendar._sync(None, google.GoogleApi(EMAIL, httpx.MockTransport(handle)), row)
    assert set(sent) == {"e1", "e2"} and row["cursor"]["sync_token"] == "2"
