"""How often the views read the database, without it: reads that go out together, and one read for several watches."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from clark.protocol import ui
from clark.ui_api import agents, home, server, views


class Socket:
    def __init__(self):
        self.got: list = []

    async def send(self, text):
        self.got.append(ui.api_message.validate_json(text))


@pytest.fixture
def shared(monkeypatch):
    """An api with one view whose reads wait for `go`; `reads` holds what each found."""
    reads, go, value = [], asyncio.Event(), {"n": 0}

    async def read(db, args):
        reads.append(value["n"])
        found = dict(value)
        await go.wait()
        if found["n"] < 0:
            raise OSError("down")
        return found

    monkeypatch.setattr(views, "VIEWS", {"v": views.ViewSpec(("t",), read)})
    return SimpleNamespace(api=server.Api(None), reads=reads, go=go, value=value)


async def settled():
    for _ in range(20):
        await asyncio.sleep(0)


async def watching(s, count: int):
    sockets = [Socket() for _ in range(count)]
    tasks = [asyncio.create_task(s.api._watch(ws, ui.Watch(request=uuid.uuid4(), view="v", args={}))) for ws in sockets]
    await settled()
    return sockets, tasks


async def test_one_change_is_read_once_for_every_watch_of_a_view(shared):
    shared.go.set()
    sockets, tasks = await watching(shared, 3)
    assert len(shared.reads) == 3  # a new watch reads for itself: it shows what is there now
    shared.go.clear()
    shared.value["n"] = 1
    shared.api.changed("t")
    await settled()
    assert shared.reads[3:] == [1]
    tasks[0].cancel()  # the watch that began the read goes: the others still get it
    await settled()
    shared.go.set()
    await settled()
    assert [ws.got[-1].data for ws in sockets] == [{"n": 0}, {"n": 1}, {"n": 1}]
    for t in tasks:
        t.cancel()


async def test_a_change_during_a_shared_read_is_read_again(shared):
    shared.go.set()
    sockets, tasks = await watching(shared, 2)
    shared.go.clear()
    shared.value["n"] = 1
    shared.api.changed("t")
    await settled()
    shared.value["n"] = 2
    shared.api.changed("t")
    late, more = await watching(shared, 1)  # never handed the read that began before the change
    assert shared.reads[2:] == [1, 2]
    shared.go.set()
    await settled()
    assert [ws.got[-1].data for ws in [*sockets, *late]] == [{"n": 2}] * 3
    for t in [*tasks, *more]:
        t.cancel()


async def test_a_failed_shared_read_is_told_to_every_watch(shared):
    shared.go.set()
    sockets, tasks = await watching(shared, 2)
    shared.value["n"] = -1
    shared.api.changed("t")
    await settled()
    assert [ws.got[-1].error.split(":")[0] for ws in sockets] == ["db_unavailable"] * 2
    for t in tasks:
        t.cancel()


class Usage:
    def __init__(self):
        self.rows: list[dict] = []
        self.asked: list[datetime] = []

    async def select(self, table, *, gt, **kw):
        since = datetime.fromisoformat(gt["at"])
        self.asked.append(since)
        return [dict(r) for r in self.rows if datetime.fromisoformat(r["at"]) > since]


def used(id: int, at: datetime) -> dict:
    return {"id": id, "at": at.isoformat(), "agent_id": "a"}


async def test_home_reads_the_usage_whole_once_and_then_only_what_is_new():
    db, now = Usage(), datetime.now(UTC)
    db.rows = [used(1, now - timedelta(days=20)), used(3, now - timedelta(minutes=2))]
    assert [r["id"] for r in await home._recent_usage(db)] == [1, 3]  # pyright: ignore[reportArgumentType]
    db.rows += [used(2, now - timedelta(minutes=3)), used(4, now)]  # 2 began earlier and was stored later
    assert {r["id"] for r in await home._recent_usage(db)} == {1, 2, 3, 4}  # pyright: ignore[reportArgumentType]
    assert now - db.asked[0] > timedelta(days=home.DAYS) and now - db.asked[1] < timedelta(hours=1)


async def test_the_usage_of_days_gone_by_leaves_the_store(monkeypatch):
    db, now = Usage(), datetime.now(UTC)
    db.rows = [used(1, now - timedelta(days=5)), used(2, now)]
    await home._recent_usage(db)  # pyright: ignore[reportArgumentType]
    monkeypatch.setattr(home, "DAYS", 3)
    assert [r["id"] for r in await home._recent_usage(db)] == [2]  # pyright: ignore[reportArgumentType]


async def test_the_agents_reads_do_not_wait_for_one_another(monkeypatch):
    """More Agents make more reads but not a longer wait: every round trip that can, goes out with the others."""
    out = most = 0

    async def answer(value):
        nonlocal out, most
        out += 1
        most = max(most, out)
        await asyncio.sleep(0.01)
        out -= 1
        return value

    async def newest(db, table, at, limit, **kw):
        return await answer([])

    monkeypatch.setattr(agents.ops, "newest", newest)
    db = SimpleNamespace(select=lambda *a, **kw: answer([]), setting=lambda key: answer("Asia/Seoul"))
    doing = await agents._activity(db, [str(i) for i in range(8)])  # pyright: ignore[reportArgumentType]
    assert len(doing) == 8 and most >= 16
