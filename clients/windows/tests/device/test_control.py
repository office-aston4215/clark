"""The laptop path in the device app: control messages from device-link go into a control session, its messages and
screen frames go back on the same socket, and `control` is reported true only while `computer-use` is not running
on this PC (D-CU). The session is a fake; no screen is touched. device-link is a raw in-process websocket server."""

import asyncio
import contextlib
import json
import time
import uuid
from http import HTTPStatus

import pytest
from websockets.asyncio.server import serve

from clark.common import hosted
from clark.device import link as device
from clark.protocol.contracts import (
    BinaryFrame,
    ControlEnd,
    ControlReady,
    ControlStart,
    Look,
    Looked,
    Welcome,
    from_device,
)

WAIT = 10


def config(port: int) -> dict:
    return {
        "url": f"ws://127.0.0.1:{port}/devices",
        "device_id": str(uuid.uuid4()),
        "name": "test laptop",
        "hosted_url": "https://example.supabase.co",
        "publishable_key": "pk",
    }


async def computer_use(connection, request):
    return connection.respond(HTTPStatus.OK, "alive\n")


@pytest.mark.parametrize("running", [False, True])
async def test_laptop_control_only_without_computer_use(running, monkeypatch):
    sessions = []

    async def session(send, receive, desktop, stopped, on_stop, owner):  # stands in for serve_control
        start = await anext(receive)
        await send(ControlReady(session=start.session, outcome="ok"))
        await send(BinaryFrame.pack(BinaryFrame.SCREEN, 1, b"\x89PNG"))
        async for _ in receive:  # as serve_control: the stop ends the session
            if stopped.is_set():
                break
        sessions.append((desktop, stopped.is_set()))

    monkeypatch.setattr(device, "serve_control", session)
    up, done = [], asyncio.Event()
    start = ControlStart(session=uuid.uuid4(), unlock=False)

    async def link(ws):
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        up.append(json.loads(await ws.recv()))  # the full state
        await ws.send(start.model_dump_json())
        up.append(await ws.recv())
        if not running:
            up.append(await ws.recv())  # the screen frame
            await ws.send(ControlEnd(session=start.session, reason="stopped").model_dump_json())
        done.set()
        await ws.wait_closed()  # the server's close waits for its handlers

    # computer-use's /alive on an ephemeral port, or a port nothing listens on
    async with serve(lambda ws: None, "127.0.0.1", 0, process_request=computer_use) as cu:
        port = cu.sockets[0].getsockname()[1]
        if not running:
            cu.close()
            await cu.wait_closed()
        monkeypatch.setattr(device, "COMPUTER_USE_ALIVE", f"http://127.0.0.1:{port}/alive")
        async with serve(link, "127.0.0.1", 0) as s:
            app = device.Device(
                config(s.sockets[0].getsockname()[1]),
                hosted.Session("t", "r", int(time.time()) + 3600, "u"),
                on_notify=lambda state: None,
            )
            app.desktop = desktop = object()
            task = asyncio.create_task(app.run())
            try:
                await asyncio.wait_for(done.wait(), WAIT)
                if not running:
                    for _ in range(WAIT * 20):
                        if sessions:
                            break
                        await asyncio.sleep(0.05)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    assert up[0]["control"] is True  # Clark can use the screen; who takes it is asked at each start
    if running:  # the Main Computer's own screen belongs to computer-use: refused, no session
        assert from_device.validate_json(up[1]) == ControlReady(session=start.session, outcome="control_off")
        assert sessions == []
    else:
        assert from_device.validate_json(up[1]) == ControlReady(session=start.session, outcome="ok")
        assert up[2] == BinaryFrame.pack(BinaryFrame.SCREEN, 1, b"\x89PNG")
        assert sessions == [(desktop, True)]  # ended by the emergency stop: the session saw it set


async def test_a_new_session_waits_for_the_last_release(monkeypatch):
    """A ControlStart right after a reconnect opens its session only once the dropped link's session has released:
    never two holds at once."""
    order = []

    async def session(send, receive, desktop, stopped, on_stop, owner):  # stands in for serve_control
        start = await anext(receive)
        order.append(("start", start.session))
        async for _ in receive:
            pass
        await asyncio.sleep(0.3)  # the release
        order.append(("released", start.session))

    async def not_running():
        return False

    monkeypatch.setattr(device, "serve_control", session)
    monkeypatch.setattr(device, "computer_use_running", not_running)
    monkeypatch.setattr(device, "RECONNECT_FIRST_SECONDS", 0)
    first, second = uuid.uuid4(), uuid.uuid4()
    hellos = []

    async def link(ws):
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        await ws.recv()  # the full state
        hellos.append(hello)
        await ws.send(ControlStart(session=first if len(hellos) == 1 else second, unlock=False).model_dump_json())
        if len(hellos) == 1:
            await asyncio.sleep(0.1)
            return  # the link drops; the device connects again at once
        await ws.wait_closed()

    async with serve(link, "127.0.0.1", 0) as s:
        app = device.Device(
            config(s.sockets[0].getsockname()[1]),
            hosted.Session("t", "r", int(time.time()) + 3600, "u"),
            on_notify=lambda state: None,
        )
        app.desktop = object()
        task = asyncio.create_task(app.run())
        try:
            for _ in range(WAIT * 20):
                if len(order) >= 3:
                    break
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert order[:3] == [("start", first), ("released", first), ("start", second)]


async def test_look_with_no_session_is_answered_and_during_one_is_busy(monkeypatch):
    answered, sent = [], []

    async def serve_look(send, look, desktop, stopped):  # stands in for the real one
        answered.append(look.seq)

    async def not_running():
        return False

    monkeypatch.setattr(device, "serve_look", serve_look)
    monkeypatch.setattr(device, "computer_use_running", not_running)
    app = device.Device(config(1), hosted.Session("t", "r", int(time.time()) + 3600, "u"), on_notify=lambda state: None)
    app.desktop = object()
    app.send_voice = lambda m: sent.append(m) or True
    await app._control(Look(seq=1, screenshot=False))
    await asyncio.wait_for(app.looking, 5)
    assert answered == [1] and sent == []
    app.control = asyncio.Queue()  # a session is open
    await app._control(Look(seq=2, screenshot=True))
    assert answered == [1] and isinstance(sent[0], Looked) and sent[0].outcome == "busy" and sent[0].seq == 2
    assert app.control.empty()  # the Look never entered the session


async def test_look_that_cannot_read_still_answers_failed(monkeypatch):
    sent = []

    async def not_running():
        return False

    class Broken:
        def read(self):
            raise RuntimeError("uia gone")

    monkeypatch.setattr(device, "computer_use_running", not_running)
    app = device.Device(config(1), hosted.Session("t", "r", int(time.time()) + 3600, "u"), on_notify=lambda state: None)
    app.desktop = Broken()
    app.send_voice = lambda m: sent.append(m) or True
    await app._control(Look(seq=9, screenshot=True))
    await asyncio.wait_for(app.looking, 5)
    (looked,) = sent
    assert isinstance(looked, Looked) and (looked.seq, looked.outcome) == (9, "failed")
    assert looked.note == "The screen could not be read (RuntimeError)."


async def test_nothing_of_a_dropped_link_reaches_the_next_one(monkeypatch):
    """A session or a look that is still finishing when its link drops answers nobody: the next link has another
    controller, whose look also has seq 1."""
    failed, asked, go_on = [], [], asyncio.Event()

    async def late(send, message):
        asked.append(1)
        await go_on.wait()
        try:
            await send(message)
        except ConnectionError:
            failed.append(message.type)
            raise

    async def session(send, receive, desktop, stopped, on_stop, owner):
        await late(send, ControlReady(session=(await anext(receive)).session, outcome="ok"))

    async def look(send, look, desktop, stopped):
        await late(send, Looked.refused(look.seq, "failed"))

    async def not_running():
        return False

    monkeypatch.setattr(device, "serve_control", session)
    monkeypatch.setattr(device, "serve_look", look)
    monkeypatch.setattr(device, "computer_use_running", not_running)
    monkeypatch.setattr(device, "RECONNECT_FIRST_SECONDS", 0)
    links, got, done = [], [], asyncio.Event()

    async def link(ws):
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        await ws.recv()  # the full state
        links.append(ws)
        if len(links) == 1:
            await ws.send(Look(seq=1, screenshot=True).model_dump_json())
            await ws.send(ControlStart(session=uuid.uuid4(), unlock=False).model_dump_json())
            while len(asked) < 2:
                await asyncio.sleep(0.01)
            return  # the link drops
        go_on.set()
        with contextlib.suppress(TimeoutError):
            while True:
                got.append(await asyncio.wait_for(ws.recv(), 0.3))
        done.set()
        await ws.wait_closed()

    async with serve(link, "127.0.0.1", 0) as s:
        app = device.Device(
            config(s.sockets[0].getsockname()[1]),
            hosted.Session("t", "r", int(time.time()) + 3600, "u"),
            on_notify=lambda state: None,
        )
        app.desktop = object()
        task = asyncio.create_task(app.run())
        try:
            await asyncio.wait_for(done.wait(), WAIT)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert got == [] and sorted(failed) == ["control_ready", "looked"]
