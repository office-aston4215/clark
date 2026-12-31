import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from clark.kernel import live
from clark.kernel.live import watch


@pytest.fixture
async def agent(db):
    """A temporary agent; deleting it cascades its messages."""
    row = await db.insert("agents", {"slug": f"test-{uuid.uuid4().hex[:12]}", "name": "test", "enabled": False})
    yield row
    await db.delete("agents", id=row["id"])


@pytest.mark.db
async def test_watch_yields_at_the_join_for_a_missed_insert(db, agent):
    await db.insert("messages", {"to_agent": agent["id"], "body": "missed"})
    it = watch(db, "message_content", f"to_agent=eq.{agent['id']}")
    try:
        await asyncio.wait_for(anext(it), 60)
        assert [m["body"] for m in await db.select("messages", to_agent=agent["id"])] == ["missed"]
    finally:
        await it.aclose()


@pytest.mark.db
async def test_watch_wakes_on_insert(db, agent):
    it = watch(db, "message_content", f"to_agent=eq.{agent['id']}")
    try:
        await asyncio.wait_for(anext(it), 60)
        await db.insert("messages", {"to_agent": agent["id"], "body": "hello"})
        # Well under the 30 s safety read, so only a Realtime event can wake it in time.
        await asyncio.wait_for(anext(it), 10)
    finally:
        await it.aclose()


@pytest.mark.db
async def test_a_deleted_row_wakes_a_watch_without_a_filter(db, agent):
    """What ends a device session whose device the owner removed (agent/tools/device.py): a filtered watch gets none."""
    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "gone", "platform": "windows"})
    woke = asyncio.Event()

    async def follow():
        async for _ in watch(db, "device_sessions", None):
            woke.set()

    task = asyncio.create_task(follow())
    try:
        await asyncio.wait_for(woke.wait(), 60)  # the join
        woke.clear()
        await db.insert("device_sessions", {"device_id": device["id"], "agent_id": agent["id"], "goal": "g"})
        await asyncio.wait_for(woke.wait(), 10)
        await asyncio.sleep(1)  # nothing else is on its way
        woke.clear()
        await db.delete("devices", id=device["id"])  # its sessions go with it
        await asyncio.wait_for(woke.wait(), 10)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await db.delete("devices", id=device["id"])


class FakeChannel:
    def __init__(self):
        self.on_change = self.on_state = self.on_sys = None
        self.bindings = []

    def on_postgres_changes(self, event, callback, table=None, schema=None, filter=None):
        self.on_change = callback
        self.bindings.append((event, table, filter, callback))
        return self

    def on_system(self, callback):
        self.on_sys = callback
        return self

    async def subscribe(self, callback):
        self.on_state = callback
        callback(live.RealtimeSubscribeStates.SUBSCRIBED, None)
        self.on_sys(type("P", (), {"extension": "postgres_changes", "status": "ok"})())
        return self


class FakeClient:
    def __init__(self):
        self.channels = []

    def channel(self, topic):
        self.channels.append(FakeChannel())
        return self.channels[-1]

    async def remove_channel(self, channel):
        pass


async def test_watch_rejoins_and_coalesces(monkeypatch):
    monkeypatch.setattr(live, "REJOIN_DELAY_SECONDS", 0)
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()
    it = watch(db, "messages", None)
    await anext(it)

    for _ in range(5):  # a burst while the consumer is busy: one wake, none lost
        client.channels[-1].on_change({})
    await asyncio.wait_for(anext(it), 1)
    nxt = asyncio.ensure_future(anext(it))
    await asyncio.sleep(0.05)
    assert not nxt.done()

    client.channels[-1].on_state(live.RealtimeSubscribeStates.CHANNEL_ERROR, None)
    await asyncio.wait_for(nxt, 1)
    assert len(client.channels) == 2  # the rejoin woke it

    client.channels[0].on_state(live.RealtimeSubscribeStates.CLOSED, None)  # the dead one, late
    await asyncio.sleep(0.05)
    assert len(client.channels) == 2  # the dead channel's report did not make the live one lost
    client.channels[-1].on_change({})
    await asyncio.wait_for(anext(it), 1)
    await it.aclose()


async def test_watch_yields_while_realtime_is_down(monkeypatch):
    monkeypatch.setattr(live, "REJOIN_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(live, "SAFETY_READ_SECONDS", 0.05)

    async def broken_subscribe(self, callback):
        raise ConnectionError("realtime down")

    monkeypatch.setattr(FakeChannel, "subscribe", broken_subscribe)
    db = type("FakeDb", (), {"client": FakeClient()})()
    it = watch(db, "messages", None)
    await asyncio.wait_for(anext(it), 2)
    await asyncio.wait_for(anext(it), 2)
    await it.aclose()


async def test_exception_building_the_channel_does_not_end_the_hub(monkeypatch):
    """M1: one exception in the hub's task must not silence every watch of the process."""
    monkeypatch.setattr(live, "REJOIN_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(live, "SAFETY_READ_SECONDS", 0.05)
    client = FakeClient()
    real, calls = client.channel, []

    def channel(topic):
        calls.append(topic)
        if len(calls) == 1:
            raise RuntimeError("cannot build a channel")
        return real(topic)

    client.channel = channel
    db = type("FakeDb", (), {"client": client})()

    it = watch(db, "messages", None)
    await asyncio.wait_for(anext(it), 2)
    async with asyncio.timeout(5):
        while not client.channels:  # the hub joins again after the failure
            await asyncio.sleep(0.01)
    assert len(calls) == 2
    await it.aclose()


async def test_wake_if_filters_callback_payloads():
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()

    it = watch(db, "messages", None, wake_if=lambda p: p["data"]["record"]["go"])
    await anext(it)
    client.channels[-1].on_change({"data": {"record": {"go": False}}})
    nxt = asyncio.ensure_future(anext(it))
    await asyncio.sleep(0.1)
    assert not nxt.done()  # a refused payload does not end the wait before the safety read
    client.channels[-1].on_change({"data": {"record": {"go": True}}})
    await asyncio.wait_for(nxt, 2)  # an accepted one does, well before the 30 s safety read
    await it.aclose()


async def test_wake_if_that_raises_wakes():
    """A raising `wake_if` must not escape the Realtime callback (it would end the client's listen loop)."""
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()

    it = watch(db, "messages", None, wake_if=lambda p: p["data"]["record"]["go"])
    await anext(it)
    nxt = asyncio.ensure_future(anext(it))
    await asyncio.sleep(0)
    client.channels[-1].on_change({})  # KeyError inside wake_if: must not raise here
    await asyncio.wait_for(nxt, 2)  # woke, well before the 30 s safety read
    await it.aclose()


async def test_one_channel_per_process():
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()
    its = [watch(db, "message_content", f"to_agent=eq.{i}") for i in range(3)]
    its.append(watch(db, "events", None))
    await asyncio.gather(*(asyncio.wait_for(anext(it), 2) for it in its))
    assert len(client.channels) == 1
    assert [b[1:3] for b in client.channels[0].bindings] == [
        ("message_content", "to_agent=eq.0"),
        ("message_content", "to_agent=eq.1"),
        ("message_content", "to_agent=eq.2"),
        ("events", None),
    ]
    client.channels[0].bindings[1][3]({})  # a change wakes the matching route only
    await asyncio.wait_for(anext(its[1]), 1)
    other = asyncio.ensure_future(anext(its[0]))
    await asyncio.sleep(0.05)
    assert not other.done()
    other.cancel()
    await asyncio.gather(other, return_exceptions=True)
    for it in its:
        await it.aclose()


async def test_binding_added_after_the_join_rejoins_once():
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()
    first = watch(db, "message_content", None)
    await anext(first)
    second, third = watch(db, "events", None), watch(db, "tasks", None)
    await asyncio.gather(*(asyncio.wait_for(anext(it), 2) for it in (second, third)))
    assert len(client.channels) == 2
    assert len(client.channels[1].bindings) == 3
    await asyncio.wait_for(anext(first), 1)  # the rejoin is a catch-up for the old watcher too
    for it in (first, second, third):
        await it.aclose()


async def test_one_safety_timer(monkeypatch):
    monkeypatch.setattr(live, "SAFETY_READ_SECONDS", 1.5)
    client = FakeClient()
    db = type("FakeDb", (), {"client": client})()
    woke: list[float] = []

    async def silent(it):
        await anext(it)  # the join
        await anext(it)  # the safety read
        woke.append(asyncio.get_running_loop().time())

    tasks = []
    for _ in range(3):  # started apart: with a timer each they would wake apart too
        tasks.append(asyncio.ensure_future(silent(watch(db, "messages", None))))
        await asyncio.sleep(0.2)
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    assert max(woke) - min(woke) < 0.15
    assert len(client.channels) == 1


class ScriptedDb:
    """Answers each wake from a script of (open conversation rows, voice heartbeat age in seconds or None), on a
    database clock; an Exception in the script is raised by the conversations read."""

    NOW = "2026-12-11T12:00:00+00:00"

    def __init__(self, script):
        self.script, self.reads = list(script), []
        self.beat_age = None

    async def select(self, table, **kw):
        self.reads.append((table, kw))
        if table == "conversations":
            rows = self.script.pop(0)
            if isinstance(rows, Exception):
                raise rows
            rows, self.beat_age = rows
            return rows
        assert (table, kw) == ("heartbeats", {"kind": "process", "id": "voice"})
        if self.beat_age is None:
            return []
        at = datetime.fromisoformat(self.NOW) - timedelta(seconds=self.beat_age)
        return [{"at": at.isoformat()}]

    async def rpc(self, name, **kw):
        assert name == "db_now"
        return self.NOW


def watching(wakes, after_each=None):
    """A `watch` that yields `wakes` times then ends; `after_each()` runs after each wake's work."""

    async def fake(db, table, filter, **kw):
        assert (table, filter) == ("conversations", None)
        for _ in range(wakes):
            yield
            if after_each:
                after_each()

    return fake


async def follow(monkeypatch, script):
    open_, states = asyncio.Event(), []
    monkeypatch.setattr(live, "watch", watching(len(script), lambda: states.append(open_.is_set())))
    await live.follow_conversation(ScriptedDb(script), open_)
    return states


OPEN = [{"id": "c1"}]


async def test_open_conversation_with_a_live_voice(monkeypatch):
    assert await follow(monkeypatch, [(OPEN, 5), ([], None)]) == [True, False]


async def test_open_row_of_a_dead_voice_does_not_hold(monkeypatch):
    stale = live.VOICE_STALE_SECONDS + 1
    assert await follow(monkeypatch, [(OPEN, 5), (OPEN, stale), (OPEN, None)]) == [True, False, False]


async def test_failed_read_counts_as_closed(monkeypatch):
    assert await follow(monkeypatch, [(OPEN, 5), RuntimeError("db down")]) == [True, False]


async def test_follow_conversation_clears_when_it_ends(monkeypatch):
    open_, woken = asyncio.Event(), asyncio.Event()

    async def fake(db, table, filter, **kw):
        yield
        woken.set()
        await asyncio.Event().wait()  # a live watch: never ends on its own

    monkeypatch.setattr(live, "watch", fake)
    task = asyncio.create_task(live.follow_conversation(ScriptedDb([(OPEN, 5)]), open_))
    await woken.wait()
    assert open_.is_set()
    task.cancel()  # the process stopping: a thread waiting on open_ must be let go
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not open_.is_set()


async def test_wake_loop_steps_at_once_on_a_wake_and_at_the_deadline(monkeypatch):
    wake = asyncio.Event()
    steps: list[int] = []

    async def fake(db, table, filter, wake_if=None):
        assert (table, filter, wake_if) == ("triggers", "kind=eq.schedule", None)
        while True:
            await wake.wait()
            wake.clear()
            yield

    async def step():
        steps.append(len(steps) + 1)
        if len(steps) == 2:
            raise RuntimeError("db down")  # logged; leaves no deadline
        if len(steps) == 3:
            return datetime.now(live.UTC) + timedelta(seconds=0.05)
        return None

    async def steps_reach(n: int) -> None:
        for _ in range(100):
            if len(steps) >= n:
                break
            await asyncio.sleep(0.01)
        assert len(steps) == n

    monkeypatch.setattr(live, "watch", fake)
    task = asyncio.create_task(live.wake_loop(None, [("triggers", "kind=eq.schedule", None)], step, "test"))
    try:
        await steps_reach(1)  # at once
        wake.set()
        await steps_reach(2)  # a wake; the step fails
        wake.set()
        await steps_reach(4)  # a wake, then the deadline that step returned, with no wake
        await asyncio.sleep(0.1)
        assert len(steps) == 4  # no deadline after the last step: it waits for a wake
    finally:
        task.cancel()
