import asyncio
import uuid

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from clark.common import config
from clark.computer_use import __main__ as main
from clark.computer_use import server
from clark.device import overlay
from clark.kernel import live
from clark.protocol import contracts
from clark.protocol.contracts import ControlStart
from clark.screen import notice

KEY = "test-control-key"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "control_key", lambda: KEY)


@pytest.fixture
async def url(key):
    async def session(send, receive, desktop, stopped, on_stop):
        await send(contracts.ControlReady(session=(await anext(receive)).session, outcome="ok"))
        async for _ in receive:  # held until the controller leaves
            pass

    cu = server.ComputerUse(desktop=None, stopped=asyncio.Event(), on_stop=lambda: None, session=session)
    async with server.listen(cu, "127.0.0.1", 0) as srv:
        yield f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"


async def _closed_with(ws) -> int:
    with pytest.raises(ConnectionClosed):
        await asyncio.wait_for(ws.recv(), 5)
    return ws.close_code


async def test_bad_key_refused(url):
    async with connect(f"{url}/control", additional_headers={"X-Clark-Key": "wrong"}) as ws:
        assert await _closed_with(ws) == server.REFUSED
    async with connect(f"{url}/control") as ws:  # no key at all
        assert await _closed_with(ws) == server.REFUSED
    with pytest.raises(InvalidStatus):  # a browser page (it sends Origin) never gets a socket
        async with connect(f"{url}/control", origin="http://evil.example", additional_headers={"X-Clark-Key": KEY}):
            pass


async def test_bad_key_refused_when_no_key_is_stored(url, monkeypatch):
    monkeypatch.setattr(config, "control_key", lambda: None)
    async with connect(f"{url}/control", additional_headers={"X-Clark-Key": ""}) as ws:
        assert await _closed_with(ws) == server.REFUSED


async def test_second_controller_refused(url):
    headers = {"X-Clark-Key": KEY}
    async with connect(f"{url}/control", additional_headers=headers) as first:
        await first.send(ControlStart(session=uuid.uuid4(), unlock=False).model_dump_json())
        assert contracts.from_device.validate_json(await first.recv()).outcome == "ok"
        async with connect(f"{url}/control", additional_headers=headers) as second:
            assert await _closed_with(second) == server.BUSY
    async with connect(f"{url}/control", additional_headers=headers) as third:  # the first left: free again
        await third.send(ControlStart(session=uuid.uuid4(), unlock=False).model_dump_json())
        assert contracts.from_device.validate_json(await third.recv()).outcome == "ok"


async def test_estop_fails_closed(monkeypatch):
    """Cleared only by a read showing the stop off; on, a failed read or a missing value set it."""
    reads = [
        RuntimeError("db down"),
        {"emergency_stop": False},
        {"emergency_stop": True},
        {"emergency_stop": False},
        RuntimeError("db down"),
        {"emergency_stop": None},
    ]
    seen = []
    stopped = asyncio.Event()
    stopped.set()  # as `serve` makes it

    class Db:
        async def select(self, table, **match):
            r = reads.pop(0)
            if isinstance(r, Exception):
                raise r
            return [r]

    async def watch(db, table, filter):
        for _ in range(len(reads)):
            yield
            seen.append(stopped.is_set())

    async def on_stop():
        stops.append(stopped.is_set())

    stops = []
    monkeypatch.setattr(live, "watch", watch)
    await server.follow_estop(Db(), stopped, on_stop)
    assert seen == [True, False, True, False, True, True]
    assert stops == [True] * 4  # after every wake that left it set


async def test_estop_read_never_clears_a_local_stop_whose_write_is_in_flight(monkeypatch):
    stopped = asyncio.Event()
    in_flight = {"on": True}

    class Db:
        async def select(self, table, **match):
            return [{"emergency_stop": False}]  # the write has not landed yet

    async def watch(db, table, filter):
        yield
        in_flight["on"] = False  # landed; the next read may clear
        yield

    seen = []

    async def watch_seen(db, table, filter):
        async for _ in watch(db, table, filter):
            yield
            seen.append(stopped.is_set())

    monkeypatch.setattr(live, "watch", watch_seen)
    await live.follow_estop(Db(), stopped, hold=lambda: in_flight["on"])
    assert seen == [True, False]


async def test_estop_read_started_while_a_write_was_in_flight_never_clears(monkeypatch):
    """The write lands (and leaves the in-flight set) while the read is still on its way: the read is stale."""
    stopped = asyncio.Event()
    in_flight = {"on": True}

    class Db:
        async def select(self, table, **match):
            in_flight["on"] = False  # the write landed after this read was taken
            return [{"emergency_stop": False}]

    async def watch(db, table, filter):
        yield

    monkeypatch.setattr(live, "watch", watch)
    await live.follow_estop(Db(), stopped, hold=lambda: in_flight["on"])
    assert stopped.is_set()


async def test_alive_and_unknown_paths(url):
    import httpx

    async with httpx.AsyncClient() as http:
        assert (await http.get(url.replace("ws", "http") + "/alive")).status_code == 200
        assert (await http.get(url.replace("ws", "http") + "/other")).status_code == 404


async def test_alive_waits_for_the_screen_thread():
    """A hung screen thread (a UI Automation call that never returns) leaves `/alive` unanswered, so the self-probe
    writes no beat and the supervisor restarts computer-use."""
    import httpx

    hung, queued = asyncio.Event(), []

    async def screen(fn):
        queued.append(fn)
        await hung.wait()
        return fn()

    cu = server.ComputerUse(desktop=None, stopped=asyncio.Event(), on_stop=lambda: None, screen=screen)
    async with server.listen(cu, "127.0.0.1", 0) as srv, httpx.AsyncClient() as http:
        alive = f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}/alive"
        for _ in range(2):  # the second waits on the first one's round trip: one item on the screen thread
            with pytest.raises(httpx.ReadTimeout):
                await http.get(alive, timeout=0.3)
        assert len(queued) == 1
        hung.set()
        assert (await http.get(alive)).status_code == 200


async def test_hold_stop_writes_the_emergency_stop():
    calls = []

    class Db:
        async def rpc(self, name, **args):
            calls.append((name, args["p_set"], bool(args["p_at"])))

    assert await server._set_stop(Db()) is True
    assert calls == [("device_stop", True, True)]


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(server, "STOP_RETRY_SECONDS", 0)
    monkeypatch.setattr(server, "STOP_ATTEMPT_SECONDS", 0.2)
    reported = []

    async def core_error(db, body):
        reported.append(body)

    monkeypatch.setattr(server.proc, "core_error", core_error)
    return reported


async def test_stop_write_retries_then_succeeds(quick):
    calls = []

    class Db:
        async def rpc(self, name, **args):
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionError("db down")
            if len(calls) == 2:
                await asyncio.sleep(5)  # one attempt hangs: its timeout ends it

    assert await server._set_stop(Db()) is True
    assert len(calls) == 3 and quick == []


async def test_stop_write_failure_is_reported(quick):
    calls = []

    class Db:
        async def rpc(self, name, **args):
            calls.append(1)
            raise ConnectionError("db down")

    assert await server._set_stop(Db()) is False
    assert len(calls) == server.STOP_ATTEMPTS and quick == [server.STOP_LOST]


async def test_stop_callback_sets_local_stop_first_and_writes(quick):
    """The hold's thread calls it: the local `stopped` is set on the loop at once, then the database is written."""
    stopped, written = asyncio.Event(), asyncio.Event()
    order = []

    class Db:
        async def rpc(self, name, **args):
            order.append(("write", stopped.is_set()))
            written.set()

    on_stop = server.stop_callback(Db(), stopped, asyncio.get_running_loop())
    await asyncio.to_thread(on_stop)  # a thread of its own, as the hold's
    await asyncio.wait_for(written.wait(), 5)
    assert stopped.is_set() and order == [("write", True)]


async def test_stop_callback_sets_local_stop_even_when_the_database_is_down(quick):
    stopped = asyncio.Event()

    class Db:
        async def rpc(self, name, **args):
            raise ConnectionError("db down")

    await asyncio.to_thread(server.stop_callback(Db(), stopped, asyncio.get_running_loop()))
    await asyncio.wait_for(stopped.wait(), 5)
    for _ in range(100):
        if quick:
            break
        await asyncio.sleep(0.05)
    assert quick == [server.STOP_LOST]


async def test_the_main_computers_warning_is_the_apps_card(monkeypatch):
    """This process takes the Main Computer's screen, so it must reach the app's card itself: without it the 3 s warning
    was a plain toast there, always (owner report 2026-12-26)."""
    seen = []

    async def serve(db, desktop):
        seen.append(notice.card)

    async def made(make):
        return None

    monkeypatch.setattr(notice, "card", None)
    monkeypatch.setattr(server, "serve", serve)
    monkeypatch.setattr(main.control, "on_screen", made)
    monkeypatch.setattr(main.capture, "physical_pixels_process", lambda: None)
    await main.main(None)
    assert seen == [overlay.control_notice]
