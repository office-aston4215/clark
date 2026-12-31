"""device-link's `/control/<device id>` in-process on a free port over a fake database (no stack): devices are raw
websocket clients that send a hello; the hosted project is a test ES256 key; the control key is a test value."""

import asyncio
import contextlib
import json
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, InvalidStatus

from clark.common import config, hosted
from clark.device_link import control, server
from clark.protocol import contracts
from clark.protocol.contracts import (
    BinaryFrame,
    ControlEnd,
    ControlEnded,
    ControlReady,
    ControlStart,
    Look,
    Looked,
    Observe,
    from_device,
    from_link,
)

URL = "https://example.supabase.co"
OWNER = str(uuid.uuid4())
JWT_KEY = ec.generate_private_key(ec.SECP256R1())
KEY = "test-control-key"
WAIT = 10  # test-only bound on waiting for the link


class FakeJwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": JWT_KEY.public_key()})()


class FakeDb:
    """Device rows as the table makes them (the state columns with their defaults); no device triggers."""

    def __init__(self):
        self.devices: dict[str, dict] = {}

    async def rpc(self, name, **args):
        assert name == "device_accept"
        return {"outcome": "applied", "duplicate": False}

    async def upsert(self, table, row):
        if table == "device_queues":
            return dict(row)
        device = self.devices.setdefault(
            row["id"], {**dict.fromkeys(contracts.STATE_FIELDS), "control": False, "unlock": "none"}
        )
        device.update(row)
        return dict(device)

    async def select(self, table, **match):
        if table == "notify_state":
            return [{"state": {}}]
        if table == "devices":
            return [dict(self.devices[match["id"]])] if match.get("id") in self.devices else []
        return []

    async def update(self, table, values, **match):
        if table != "devices" or match["id"] not in self.devices:
            return []
        self.devices[match["id"]].update(values)
        return [{**self.devices[match["id"]], "state_at": "now"}]


RELAYED: list[bytes] = []  # every frame the device-link handed to `voice`


class FakeRelay:
    def __init__(self, device_id, url):
        pass

    async def run(self, ws):
        await asyncio.Event().wait()

    def send(self, raw):
        RELAYED.append(raw)


@pytest.fixture
async def link(monkeypatch):
    monkeypatch.setattr(config, "control_key", lambda: KEY)
    monkeypatch.setattr(server, "Relay", FakeRelay)
    RELAYED.clear()
    handler = server.Link(FakeDb(), verifier=lambda url: hosted.Verifier(url, jwks=FakeJwks()))

    async def auth():
        return {"url": URL, "publishable_key": None, "owner_user_id": OWNER}

    handler.auth = auth
    handler.stopped.clear()  # the emergency stop read as off
    async with serve(handler.handler, "127.0.0.1", 0, process_request=handler.process_request) as s:
        handler.port = s.sockets[0].getsockname()[1]
        yield handler


@contextlib.asynccontextmanager
async def a_device(link, device_id=None):
    """A connected device: hello sent, welcome read."""
    device_id = device_id or str(uuid.uuid4())
    claims = {"sub": OWNER, "aud": "authenticated", "aal": "aal2", "exp": int(time.time()) + 3600}
    token = jwt.encode(claims, JWT_KEY, algorithm="ES256", headers={"kid": "k1"})
    async with connect(f"ws://127.0.0.1:{link.port}/devices") as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "hello",
                    "token": token,
                    "device_id": device_id,
                    "name": "laptop",
                    "platform": "windows",
                    "protocol": contracts.PROTOCOL,
                    "queue": str(uuid.uuid4()),
                }
            )
        )
        assert json.loads(await recv(ws))["type"] == "welcome"
        ws.device_id = device_id
        yield ws


def a_controller(link, device_id, **headers):
    return connect(
        f"ws://127.0.0.1:{link.port}/control/{device_id}", additional_headers={"X-Clark-Key": KEY, **headers}
    )


async def recv(ws):
    return await asyncio.wait_for(ws.recv(), WAIT)


async def closed(ws) -> tuple[int, str, list]:
    """Reads until the close: its code, its reason and what came before."""
    seen = []
    with pytest.raises(ConnectionClosed):
        while True:
            seen.append(await recv(ws))
    return ws.close_code, ws.close_reason, seen


async def nothing_more(ws) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ws.recv(), 0.3)


async def test_control_forwards_to_one_device(link):
    session = uuid.uuid4()
    async with a_device(link) as laptop, a_device(link) as other:
        async with a_controller(link, laptop.device_id) as ws:
            await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
            assert from_link.validate_json(await recv(laptop)) == ControlStart(session=session, unlock=False)
            await laptop.send(ControlReady(session=session, outcome="ok").model_dump_json())
            assert from_device.validate_json(await recv(ws)) == ControlReady(session=session, outcome="ok")
            await ws.send(Observe(seq=1, screenshot=True).model_dump_json())
            assert from_link.validate_json(await recv(laptop)) == Observe(seq=1, screenshot=True)
            frame = BinaryFrame.pack(BinaryFrame.SCREEN, 1, b"\x89PNG")
            await laptop.send(frame)
            assert await recv(ws) == frame
            async with a_controller(link, laptop.device_id) as second:  # one controller per device
                assert (await closed(second))[0] == control.BUSY
        # the controller left: the device releases at once
        assert from_link.validate_json(await recv(laptop)) == ControlEnd(session=session, reason="controller_gone")
        await nothing_more(other)
        async with a_controller(link, laptop.device_id) as ws:  # free again; a message outside control_types: 4400
            await ws.send(json.dumps({"type": "stop"}))
            assert (await closed(ws))[0] == control.BROKEN


async def test_control_refuses_bad_key_origin_and_tunnel(link, monkeypatch):
    async with a_device(link) as laptop:
        async with a_controller(link, laptop.device_id, **{"X-Clark-Key": "wrong"}) as ws:
            assert (await closed(ws))[0] == control.REFUSED
        monkeypatch.setattr(config, "control_key", lambda: None)  # no key made yet: everyone is refused
        async with a_controller(link, laptop.device_id) as ws:
            assert (await closed(ws))[0] == control.REFUSED
        monkeypatch.setattr(config, "control_key", lambda: KEY)
        for headers in ({"Origin": "http://evil.example"}, {"Cf-Connecting-Ip": "203.0.113.9"}, {"Cf-Ray": "8a1b"}):
            with pytest.raises(InvalidStatus):  # no socket at all: a browser page or traffic through the tunnel
                async with a_controller(link, laptop.device_id, **headers):
                    pass
        await nothing_more(laptop)


async def test_screen_frame_never_reaches_voice(link):
    mic = BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x01\x00")
    screen = BinaryFrame.pack(BinaryFrame.SCREEN, 1, b"\x89PNG")
    async with a_device(link) as laptop:
        await laptop.send(screen)  # no controller: dropped
        await laptop.send(mic)
        async with a_controller(link, laptop.device_id) as ws:
            await ws.send(ControlStart(session=uuid.uuid4(), unlock=False).model_dump_json())
            await recv(laptop)
            await laptop.send(screen)
            assert await recv(ws) == screen
            await laptop.send(mic)
            for _ in range(WAIT * 20):
                if len(RELAYED) == 2:
                    break
                await asyncio.sleep(0.05)
    assert RELAYED == [mic, mic]


async def test_offline_device_closed_4404(link):
    async with a_controller(link, uuid.uuid4()) as ws:  # never connected
        assert (await closed(ws))[:2] == (control.OFFLINE, "offline")
    async with a_controller(link, "not-a-uuid") as ws:
        assert (await closed(ws))[:2] == (control.OFFLINE, "offline")
    session = uuid.uuid4()
    async with a_device(link) as laptop:
        ws = await a_controller(link, laptop.device_id)
        await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
        await recv(laptop)
    # the device dropped mid-session: the controller is told, then closed
    code, reason, seen = await closed(ws)
    assert (code, reason) == (control.OFFLINE, "offline")
    assert [from_device.validate_json(m) for m in seen] == [contracts.ControlEnded(session=session, reason="error")]


async def test_estop_ends_device_control(link):
    session = uuid.uuid4()
    async with a_device(link) as laptop, a_controller(link, laptop.device_id) as ws:
        await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
        await recv(laptop)
        link.stopped.set()
        await link.stop_control()
        assert from_link.validate_json(await recv(laptop)) == ControlEnd(session=session, reason="stopped")
        later = uuid.uuid4()  # a new session while the stop is on never reaches the device
        await ws.send(ControlStart(session=later, unlock=False).model_dump_json())
        assert from_device.validate_json(await recv(ws)) == contracts.ControlEnded(session=later, reason="stopped")
        await nothing_more(laptop)


def test_estop_starts_on():
    """`Link` starts with the emergency stop unknown (on) until the first read."""
    assert server.Link(FakeDb()).stopped.is_set()


async def test_state_with_control_and_unlock_updates_the_row(link):
    async with a_device(link) as laptop:
        await laptop.send(contracts.State(control=True, unlock="ready").model_dump_json())
        for _ in range(WAIT * 20):
            if link.db.devices[laptop.device_id]["control"]:
                break
            await asyncio.sleep(0.05)
        row = link.db.devices[laptop.device_id]
    assert (row["control"], row["unlock"]) == (True, "ready")


async def test_a_session_the_device_ended_is_not_ended_again(link):
    """After ControlEnded or a ControlReady that did not start a session, a drop sends no ControlEnded(error) and
    the controller leaving sends no ControlEnd."""
    session = uuid.uuid4()
    async with a_device(link) as laptop:
        ws = await a_controller(link, laptop.device_id)
        await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
        await recv(laptop)
        await laptop.send(contracts.ControlEnded(session=session, reason="taken_back").model_dump_json())
        assert from_device.validate_json(await recv(ws)) == contracts.ControlEnded(session=session, reason="taken_back")
    code, _, seen = await closed(ws)
    assert (code, seen) == (control.OFFLINE, [])
    async with a_device(link) as laptop:
        async with a_controller(link, laptop.device_id) as ws:
            await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
            await recv(laptop)
            await laptop.send(ControlReady(session=session, outcome="locked").model_dump_json())
            await recv(ws)
        await nothing_more(laptop)


async def test_look_refused_when_stopped(link):
    """While the stop is on, a Look is answered `stopped` here and never reaches the device."""
    async with a_device(link) as laptop, a_controller(link, laptop.device_id) as ws:
        link.stopped.set()
        await ws.send(Look(seq=3, screenshot=True).model_dump_json())
        got = from_device.validate_json(await recv(ws))
        assert isinstance(got, Looked) and (got.seq, got.outcome, got.nodes) == (3, "stopped", [])
        await nothing_more(laptop)


async def test_look_passes_to_the_device(link):
    async with a_device(link) as laptop, a_controller(link, laptop.device_id) as ws:
        await ws.send(Look(seq=3, screenshot=False).model_dump_json())
        assert from_link.validate_json(await recv(laptop)) == Look(seq=3, screenshot=False)


async def test_a_device_that_came_back_ends_the_session_of_its_old_connection(link):
    """A phone that changed networks connects again long before its old connection's ping timeout: that connection's
    session is over now, not when the ping gives up, and the device is free for the next controller."""
    session = uuid.uuid4()
    async with a_device(link) as old, a_controller(link, old.device_id) as ws:
        await ws.send(ControlStart(session=session, unlock=False).model_dump_json())
        await recv(old)
        async with a_device(link, old.device_id) as new:
            code, _, seen = await closed(ws)
            assert code == control.OFFLINE
            assert [from_device.validate_json(m) for m in seen] == [ControlEnded(session=session, reason="error")]
            async with a_controller(link, old.device_id) as again:
                await again.send(ControlStart(session=session, unlock=False).model_dump_json())
                assert from_link.validate_json(await recv(new)) == ControlStart(session=session, unlock=False)
