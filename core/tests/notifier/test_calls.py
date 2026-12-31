"""The call schedule and the ladder's call branch against the real tables (marker db), the voice gate and the clock
faked: the `world` of test_ladder.py. The database writes `ring_until` and a drop's `next_at` with its own clock, so a
test reads those deadlines from the row instead of from T0."""

from datetime import datetime, timedelta

import pytest
from tests.notifier import test_ladder
from tests.notifier.test_ladder import LIVE, SECONDS, T0, event_of, finish, report, row

from clark.notifier import calls, ladder

pytestmark = pytest.mark.db
RING, RETRY = 30, 300  # settings call.ring_seconds, call.retry_seconds
world = test_ladder.world  # the same fixture


async def go(w, now):
    """One notifier pass: the ladder, then the call."""
    await ladder.step(w.db, now, w.seen)
    return await calls.step(w.db, now)


async def live(w):
    rows = await w.db.select("calls", in_={"state": LIVE})
    return rows[0] if rows else None


async def call_of(w, r):
    return (await w.db.select("calls", id=(await row(w, r))["call_id"]))[0]


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


async def ringing(w, *ages):
    """High reports past their deadline (`ages`, seconds before T0) rung at a closed gate; (reports, call)."""
    rs = [await report(w, age) for age in ages or (SECONDS + 1,)]
    w.open = False
    await go(w, T0)
    return rs, await live(w)


async def timed_out(w):
    """A report whose first ring timed out; (report, waiting call)."""
    (r,), c = await ringing(w)
    await go(w, at(c["ring_until"]) + timedelta(seconds=1))
    return r, await live(w)


async def answered(w, c):
    """The call answered and its conversation open (the voice server's part), the gate open as a conversation makes
    it."""
    await w.db.update("calls", {"state": "connected"}, id=c["id"])
    conv = await w.db.insert("conversations", {"call_id": c["id"]})
    w.made["conversations"].append(conv["id"])
    w.open = True
    return conv


async def test_closed_gate_rings_instead_of_waiting(world):
    assert (await world.db.setting("call.ring_seconds"), await world.db.setting("call.retry_seconds")) == (RING, RETRY)
    (r,), c = await ringing(world)
    for minutes in (1, 10):  # still ringing: nothing more is written
        await go(world, T0 + timedelta(minutes=minutes))
    got = await row(world, r)
    assert (got["ladder_state"], got["call_id"], got["ladder_event"]) == ("calling", c["id"], None)
    assert (c["origin"], c["state"], c["tries"]) == ("ladder", "ringing", 1)
    assert world.writes == {"update": 0, "rpc": 1}


async def test_open_gate_still_speaks_without_call(world):
    r = await report(world, SECONDS + 1)
    await go(world, T0)
    got = await row(world, r)
    assert (got["ladder_state"], got["call_id"]) == ("speaking", None) and await live(world) is None


async def test_ring_timeout_waits_retry_seconds(world):
    (r,), c = await ringing(world)
    now = at(c["ring_until"]) + timedelta(seconds=1)
    assert await go(world, now - timedelta(seconds=2)) == at(c["ring_until"])  # before the timeout: its deadline
    assert await go(world, now) == now + timedelta(seconds=RETRY)
    c = await live(world)
    assert (c["state"], at(c["next_at"]), c["tries"]) == ("waiting", now + timedelta(seconds=RETRY), 1)
    assert (await row(world, r))["ladder_state"] == "calling"


async def test_waiting_rings_again_with_gate_closed(world):
    _, c = await timed_out(world)
    now = at(c["next_at"])
    assert await go(world, now - timedelta(seconds=1)) == now  # not yet
    assert await go(world, now) == now + timedelta(seconds=RING)
    again = await live(world)
    assert (again["id"], again["state"], again["tries"]) == (c["id"], "ringing", 2)
    assert at(again["ring_until"]) == now + timedelta(seconds=RING)


async def test_waiting_goes_to_voice_when_gate_opens(world):
    r, c = await timed_out(world)
    world.open = True
    await go(world, at(c["next_at"]))
    ended = (await world.db.select("calls", id=c["id"]))[0]
    assert (ended["state"], ended["result"], ended["ended_reason"]) == ("ended", "cancelled", "cancelled")
    assert ((got := await row(world, r))["ladder_state"], got["call_id"]) == (None, None)
    await go(world, at(c["next_at"]))  # the next pass (the released rows wake it): today's ladder speaks them
    assert (await row(world, r))["ladder_state"] == "speaking"


async def test_read_cancels_ringing_call(world):
    (r,), c = await ringing(world)
    await world.db.update("message_delivery", {"read_at": "now"}, message_id=r["id"])  # read on the PC
    await go(world, T0)
    ended = (await world.db.select("calls", id=c["id"]))[0]
    assert (ended["state"], ended["result"]) == ("ended", "cancelled")
    for hours in (1, 5):  # nothing is dialled again
        await go(world, at(c["ring_until"]) + timedelta(hours=hours))
    assert await live(world) is None and (await row(world, r))["ladder_state"] is None


async def test_owner_conversation_cancels_call(world):
    (r,), c = await ringing(world)
    conv = await world.db.insert("conversations", {})  # a talk request's: no call_id
    world.made["conversations"].append(conv["id"])
    world.open = True  # an open conversation opens the gate
    await go(world, T0)
    assert (await world.db.select("calls", id=c["id"]))[0]["result"] == "cancelled"
    await go(world, T0)
    assert (await row(world, r))["ladder_state"] == "speaking"


async def test_estop_stops_call(world):
    (r,), c = await ringing(world)
    world.stop = True
    assert await go(world, T0) is None
    ended = (await world.db.select("calls", id=c["id"]))[0]
    assert (ended["state"], ended["result"], ended["ended_reason"]) == ("ended", "stopped", "stopped")
    assert (await row(world, r))["ladder_state"] is None


async def test_answered_ladder_call_speaks_once(world):
    (r,), c = await ringing(world)
    await answered(world, c)
    await go(world, T0)
    rpc = world.writes["rpc"]
    await go(world, T0 + timedelta(seconds=5))
    assert world.writes["rpc"] == rpc  # the second pass writes nothing
    event = await event_of(world, r)
    assert event["dedup_key"] == f"report_ladder:call:{c['id']}:1" and event["payload"] == {"messages": [r["id"]]}
    assert event["body"].startswith(ladder.LADDER_TEXT + calls.CALL_LINE) and r["id"] in event["body"]
    assert calls.CALL_LINE.strip() == "The owner answered your call: speak first."
    assert len(await world.db.select("events", dedup_key=event["dedup_key"])) == 1


async def test_answered_core_call_writes_call_answered_event(world):
    call_id = await world.db.rpc("call_start", p_reason="the build broke")
    c = (await world.db.select("calls", id=call_id))[0]
    await answered(world, c)
    await go(world, T0)
    await go(world, T0 + timedelta(seconds=5))
    events = await world.db.select("events", dedup_key=f"call_answered:{call_id}:1")
    world.made["events"] += [e["id"] for e in events]
    assert len(events) == 1
    assert (events[0]["source"], events[0]["agent_id"]) == ("call_answered", world.core["id"])
    assert events[0]["body"] == "The owner answered your call. Your reason: the build broke"


async def test_dropped_call_rings_again_now(world):
    (r,), c = await ringing(world)
    conv = await answered(world, c)
    await go(world, T0)
    event = await event_of(world, r)
    world.made["events"].append(event["id"])  # the row's next event replaces it
    await world.db.update("conversations", {"closed_at": "now"}, id=conv["id"])  # the link dropped mid-sentence
    await finish(world, event, spans=[(True, False)], conversation=False)
    await world.db.rpc("call_drop", p_call=c["id"])
    world.open = False
    dropped = await live(world)
    now = at(dropped["next_at"])  # the drop's next_at is its own time: at once, not retry_seconds later
    assert await go(world, now) == now + timedelta(seconds=RING)
    got = await row(world, r)
    assert (got["ladder_state"], got["ladder_tries"], got["call_id"]) == ("calling", 1, c["id"])
    again = await live(world)
    assert (again["id"], again["state"], again["tries"]) == (c["id"], "ringing", 3)  # 1, the drop, the redial
    assert dropped["dropped"] and not again["dropped"]  # a redial that rings out is a missed call
    await answered(world, again)  # answered again: a new dedup key, a new event
    await go(world, now)
    assert (await event_of(world, r))["dedup_key"] == f"report_ladder:call:{c['id']}:3"


async def test_hung_up_call_does_not_ring_again(world):
    """The owner hangs up while a report is told: the report is cut, not retried, and no call rings again.
    Even a span marked unheard (Core's link lost before the hang-up) counts as cut on a call the owner ended."""
    (r,), c = await ringing(world)
    conv = await answered(world, c)
    await go(world, T0)
    event = await event_of(world, r)
    await world.db.rpc("call_finish", p_call=c["id"], p_reason="owner", p_result="answered")  # voice ends it first
    await world.db.update("conversations", {"closed_at": "now"}, id=conv["id"])
    await finish(world, event, spans=[(True, False)], conversation=False)
    world.open = False
    for minutes in (0, 10, 60):
        await go(world, T0 + timedelta(minutes=minutes))
    got = await row(world, r)
    assert (got["ladder_result"], got["ladder_state"], got["read_at"]) == ("cut", "speaking", None)
    assert await live(world) is None


async def test_dropped_call_reports_go_to_voice_when_gate_opens(world):
    """The unheard report of a dropped call is not held by the "gate seen closed" rule once the gate opens."""
    (r,), c = await ringing(world)
    conv = await answered(world, c)
    await go(world, T0)
    event = await event_of(world, r)
    world.made["events"].append(event["id"])  # the row's next event replaces it
    await world.db.update("conversations", {"closed_at": "now"}, id=conv["id"])
    await finish(world, event, spans=[(True, False)], conversation=False)
    await world.db.rpc("call_drop", p_call=c["id"])
    world.seen.clear()  # as after a restart: only the row says it rang
    now = at((await live(world))["next_at"])
    await go(world, now)  # gate open: the call is cancelled, the report released
    await go(world, now)
    assert (await row(world, r))["ladder_state"] == "speaking"
    assert (await event_of(world, r))["dedup_key"] == f"report_ladder:{r['id']}:1"


async def test_reports_joined_to_core_call_are_told_on_answer(world):
    call_id = await world.db.rpc("call_start", p_reason="the build broke")
    r = await report(world, SECONDS + 1)
    world.open = False
    await go(world, T0)  # the closed gate joins the report to the core call
    assert ((got := await row(world, r))["ladder_state"], got["call_id"]) == ("calling", call_id)
    await answered(world, (await world.db.select("calls", id=call_id))[0])
    await go(world, T0)
    await go(world, T0 + timedelta(seconds=5))
    answered_events = await world.db.select("events", dedup_key=f"call_answered:{call_id}:1")
    world.made["events"] += [e["id"] for e in answered_events]
    assert len(answered_events) == 1
    event = await event_of(world, r)
    assert event["dedup_key"] == f"report_ladder:call:{call_id}:1" and event["payload"] == {"messages": [r["id"]]}
    assert event["body"].startswith(ladder.LADDER_TEXT + calls.CALL_LINE)
    assert len(await world.db.select("events", dedup_key=event["dedup_key"])) == 1


async def test_core_call_waits_while_owner_conversation_is_open(world):
    """A core call due while the owner talks does not ring (no second voice channel): it waits another retry period."""
    call_id = await world.db.rpc("call_start", p_reason="the build broke")
    c = (await world.db.select("calls", id=call_id))[0]
    now = at(c["ring_until"]) + timedelta(seconds=1)
    await go(world, now)  # the ring timed out: waiting
    due = at((await live(world))["next_at"])
    conv = await world.db.insert("conversations", {})  # a talk request's: no call_id
    world.made["conversations"].append(conv["id"])
    assert await go(world, due) == due + timedelta(seconds=RETRY)
    c = await live(world)
    assert (c["state"], at(c["next_at"]), c["tries"]) == ("waiting", due + timedelta(seconds=RETRY), 1)
    await world.db.update("conversations", {"closed_at": "now"}, id=conv["id"])
    await go(world, due + timedelta(seconds=RETRY))
    assert (await live(world))["state"] == "ringing"


async def test_calling_row_of_ended_call_returns_to_the_ladder(world):
    """`results` set the row `calling` from its read of live calls just as the call ended: the next pass finds it."""
    (r,), c = await ringing(world)
    ended = {"state": "ended", "result": "cancelled", "ended_reason": "call_end", "ended_at": "now"}
    await world.db.update("calls", ended, id=c["id"])  # ended without releasing the row
    assert (await row(world, r))["ladder_state"] == "calling"
    due, _ = await ladder.deadline(world.db, T0, SECONDS)
    assert r["id"] in [d["id"] for d in due]
    world.open = True
    await go(world, T0)
    assert (await row(world, r))["ladder_state"] == "speaking"


async def test_new_high_report_joins_live_call(world):
    _, c = await ringing(world)
    second = await report(world, 0)
    await go(world, T0 + timedelta(seconds=SECONDS + 1))
    assert (await row(world, second))["call_id"] == c["id"] and (await row(world, second))["ladder_state"] == "calling"
    assert len(await world.db.select("calls", in_={"state": LIVE})) == 1


async def test_declined_report_stays_unread(world):
    (r,), c = await ringing(world)
    assert await world.db.rpc("call_decline", p_call=c["id"]) is True
    for hours in (0, 1, 5):
        await go(world, at(c["ring_until"]) + timedelta(hours=hours))
    got = await row(world, r)
    assert (got["ladder_result"], got["read_at"], got["ladder_state"], got["ladder_event"]) == (
        "declined",
        None,
        None,
        None,
    )
    assert await live(world) is None
