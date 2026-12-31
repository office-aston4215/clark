"""What becomes of the ops under way when their app's socket goes: a change ends, a read stops. No database."""

import asyncio
import json
import time
import uuid

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from clark.kernel import owner
from clark.protocol import ui
from clark.ui_api import ops, server

WAIT = 20  # test-only bound


class NoRows:
    async def select(self, table, **kw):
        return []

    async def setting(self, key):
        return {}


@pytest.fixture
def started(monkeypatch):
    """Ops `t.change` and `t.read`: each says that it began, then waits for `go`; `ended` says how it went."""
    began, go, ended = asyncio.Queue(), asyncio.Event(), {}

    def slow(name):
        async def run(db, args, caller):
            began.put_nowait(name)
            try:
                await go.wait()
            except asyncio.CancelledError:
                ended[name] = "cancelled"
                raise
            ended[name] = "done"
            return {}

        return run

    async def claims(*_):
        return {"sub": "o", "exp": time.time() + 3600}

    monkeypatch.setattr(owner, "claims", claims)
    monkeypatch.setitem(ops.OPS, "t.change", ops.Op(ops.NoArgs, slow("change")))
    monkeypatch.setitem(ops.OPS, "t.read", ops.Op(ops.NoArgs, slow("read"), wakes=False))
    return began, go, ended


async def running(ws, began, *names) -> None:
    hello = {"type": "hello", "token": "t", "device_id": str(uuid.uuid4()), "protocol": ui.UI_PROTOCOL}
    await ws.send(json.dumps(hello))
    await ws.recv()
    for name in names:
        await ws.send(ui.Call(request=uuid.uuid4(), op=name, args={}).model_dump_json())
        await asyncio.wait_for(began.get(), WAIT)


async def until(true) -> None:
    async with asyncio.timeout(WAIT):
        while not true():
            await asyncio.sleep(0.01)


async def test_a_change_ends_after_its_socket_dropped_and_a_read_stops(started):
    began, go, ended = started
    api = server.Api(NoRows(), seal_key=lambda: "KEY")
    async with serve(api.handler, "127.0.0.1", 0) as listener:
        port = next(iter(listener.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}") as ws:
            await running(ws, began, "t.change", "t.read")
            ws.transport.abort()  # the network went, no close frame
        await until(lambda: ended)
        assert ended == {"read": "cancelled"} and not api.sockets
        woken = api.changes
        go.set()
        await until(lambda: "change" in ended)
        assert ended["change"] == "done"
        await until(lambda: api.changes > woken)  # the other apps' pages read again


async def test_the_listener_ends_only_after_the_changes_under_way(started):
    began, go, ended = started
    api = server.Api(NoRows(), seal_key=lambda: "KEY")
    listener = await serve(api.handler, "127.0.0.1", 0)
    async with connect(f"ws://127.0.0.1:{next(iter(listener.sockets)).getsockname()[1]}") as ws:
        await running(ws, began, "t.change")
        listener.close()
        await ws.wait_closed()  # the app is told at once
        assert not ended
        go.set()
        await asyncio.wait_for(listener.wait_closed(), WAIT)
        assert ended == {"change": "done"}


async def test_a_handler_that_fails_closes_its_socket_before_the_change_ends(started, monkeypatch):
    began, go, ended = started
    api = server.Api(NoRows(), seal_key=lambda: "KEY")
    async with serve(api.handler, "127.0.0.1", 0) as listener:
        async with connect(f"ws://127.0.0.1:{next(iter(listener.sockets)).getsockname()[1]}") as ws:
            await running(ws, began, "t.change")

            async def down(*_):
                raise OSError("the database is down")

            monkeypatch.setattr(owner, "claims", down)
            await ws.send(ui.Auth(token="t").model_dump_json())
            await asyncio.wait_for(ws.wait_closed(), WAIT)
            assert ws.close_code == 1011 and not ended
        go.set()
        await until(lambda: ended == {"change": "done"})
