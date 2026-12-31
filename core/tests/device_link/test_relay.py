"""The relay between device-link and `voice` (D-BG): device-link's handler in-process on a free port
with an in-memory database and the token check replaced, and a fake `voice` listener. No database, no hosted project."""

import asyncio
import json
import sys
import time
import uuid

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve as ws_serve

from clark.device_link import relay, server
from clark.protocol import contracts
from clark.protocol.contracts import BinaryFrame

WAIT = 5  # test-only bound on a socket answer
CONV = str(uuid.uuid4())


class FakeDb:
    def __init__(self):
        self.updates: list[tuple[str, dict, dict]] = []

    async def upsert(self, table, row):
        return dict(row)

    async def select(self, table, **match):
        return [{"id": 1, "state": {}}] if table == "notify_state" else []

    async def update(self, table, values, **match):
        self.updates.append((table, values, match))
        return []


class FakeVoice:
    """`voice`'s `/device/<id>` path: every connection's path and what it received; `up` is the live connection."""

    def __init__(self):
        self.paths: list[str] = []
        self.received: asyncio.Queue = asyncio.Queue()
        self.gone = asyncio.Event()
        self.up = None
        self.connected = asyncio.Event()

    async def handler(self, ws):
        self.paths.append(ws.request.path)
        old, self.up = self.up, ws
        self.connected.set()
        if old is not None:  # like `Voice.device_connected`: a newer connection of the device replaces the older
            await old.close()
        try:
            async for raw in ws:
                await self.received.put(raw)
        finally:
            self.gone.set()


@pytest.fixture
async def voice():
    fake = FakeVoice()
    async with ws_serve(fake.handler, "127.0.0.1", 0, max_size=None) as s:
        fake.url = f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}"
        yield fake


@pytest.fixture
async def link(voice, monkeypatch):
    monkeypatch.setattr(relay, "RECONNECT_FIRST_SECONDS", 0.05)  # the test does not wait a real second
    link = server.Link(FakeDb(), voice_url=voice.url)

    async def owner(token):
        return {"sub": "owner", "exp": time.time() + 3600}

    link._owner = owner
    async with ws_serve(link.handler, "127.0.0.1", 0, process_request=link.process_request) as s:
        link.url = f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/devices"
        yield link


async def device(link, voice):
    device_id = str(uuid.uuid4())
    ws = await connect(link.url, max_size=None)
    await ws.send(
        json.dumps(
            {
                "type": "hello",
                "token": "t",
                "device_id": device_id,
                "name": "phone",
                "platform": "android",
                "protocol": contracts.PROTOCOL,
                "queue": str(uuid.uuid4()),
            }
        )
    )
    assert json.loads(await asyncio.wait_for(ws.recv(), WAIT))["type"] == "welcome"
    await asyncio.wait_for(voice.connected.wait(), WAIT)
    return device_id, ws


def talk_start() -> str:
    return json.dumps(
        {"type": "talk_start", "conversation_id": CONV, "stt": [{"provider": "local"}], "tts": [{"provider": "local"}]}
    )


async def test_voice_message_relayed_both_ways(link, voice):
    device_id, ws = await device(link, voice)
    assert voice.paths == [f"/device/{device_id}"]
    up = json.dumps({"type": "cut_in", "conversation_id": CONV})
    await ws.send(up)
    assert await asyncio.wait_for(voice.received.get(), WAIT) == up
    await voice.up.send(talk_start())
    assert await asyncio.wait_for(ws.recv(), WAIT) == talk_start()
    await ws.close()


async def test_binary_frames_relayed(link, voice):
    _, ws = await device(link, voice)
    mic = BinaryFrame.pack(BinaryFrame.MIC, 7, b"\x01\x02" * 320)
    await ws.send(mic)
    assert await asyncio.wait_for(voice.received.get(), WAIT) == mic
    tts = BinaryFrame.pack(BinaryFrame.TTS, 2, b"\x03\x04" * 100)
    await voice.up.send(tts)
    assert await asyncio.wait_for(ws.recv(), WAIT) == tts
    await ws.close()


def talk_moved() -> str:
    return json.dumps({"type": "talk_moved", "conversation_id": CONV, "device_name": "phone", "call_id": None})


@pytest.mark.parametrize("opened", [talk_start, talk_moved])  # moved: the watch shows a talk heard elsewhere
async def test_relay_drop_ends_talk(link, voice, opened):
    _, ws = await device(link, voice)
    await voice.up.send(opened())
    await asyncio.wait_for(ws.recv(), WAIT)
    await voice.up.close()
    assert json.loads(await asyncio.wait_for(ws.recv(), WAIT)) == {"type": "talk_end", "conversation_id": CONV}
    await ws.close()


async def test_relay_reconnects(link, voice):
    device_id, ws = await device(link, voice)
    voice.connected.clear()
    await voice.up.close()
    await asyncio.wait_for(voice.connected.wait(), WAIT)
    assert voice.paths == [f"/device/{device_id}"] * 2
    voice.gone.clear()
    await ws.close()  # the device leaves: so does its relay, and `voice` sees it go
    await asyncio.wait_for(voice.gone.wait(), WAIT)


async def test_non_voice_messages_unchanged(link, voice):
    device_id, ws = await device(link, voice)
    await ws.send(json.dumps({"type": "fcm", "token": "new"}))
    await ws.send(
        json.dumps(
            {
                "type": "hello",
                "token": "t",
                "device_id": device_id,
                "name": "phone",
                "platform": "android",
                "protocol": contracts.PROTOCOL,
                "queue": str(uuid.uuid4()),
            }
        )
    )
    assert json.loads(await asyncio.wait_for(ws.recv(), WAIT)) == {"type": "bye", "reason": "unexpected hello"}
    assert ("devices", {"fcm_token": "new"}, {"id": device_id}) in link.db.updates
    assert voice.received.empty()


async def test_one_relay_per_device(link, voice):
    device_id, old = await device(link, voice)
    voice.connected.clear()
    new = await connect(link.url, max_size=None)  # the same device again before the old socket's ping timeout
    await new.send(
        json.dumps(
            {
                "type": "hello",
                "token": "t",
                "device_id": device_id,
                "name": "phone",
                "platform": "android",
                "protocol": contracts.PROTOCOL,
                "queue": str(uuid.uuid4()),
            }
        )
    )
    assert json.loads(await asyncio.wait_for(new.recv(), WAIT))["type"] == "welcome"
    await asyncio.wait_for(voice.connected.wait(), WAIT)
    await voice.up.send(talk_start())
    assert await asyncio.wait_for(new.recv(), WAIT) == talk_start()
    await asyncio.sleep(relay.RECONNECT_FIRST_SECONDS * 6)  # several reconnect periods
    assert voice.paths == [f"/device/{device_id}"] * 2  # no churn between two relays
    with pytest.raises(TimeoutError):  # no false TalkEnd to the live connection
        await asyncio.wait_for(new.recv(), relay.RECONNECT_FIRST_SECONDS * 2)
    await old.close()
    await new.close()


async def test_unexpected_error_keeps_relaying(link, voice, monkeypatch):
    failed = []

    def broken(self, text):
        if not failed:
            failed.append(text)
            raise RuntimeError("boom")

    monkeypatch.setattr(relay.Relay, "_track", broken)
    device_id, ws = await device(link, voice)
    voice.connected.clear()
    await voice.up.send(talk_start())
    await asyncio.wait_for(voice.connected.wait(), WAIT)  # logged, then connected again
    assert failed and voice.paths == [f"/device/{device_id}"] * 2
    await ws.close()


async def test_sender_failure_closes_connection(voice, monkeypatch):
    async def broken_sender(self, socket, out):
        raise OSError("send failed")

    class Device:
        async def send(self, data):
            pass

    monkeypatch.setattr(relay.Relay, "_sender", broken_sender)
    r = relay.Relay(str(uuid.uuid4()), voice.url)
    with pytest.raises(OSError, match="send failed"):
        await asyncio.wait_for(r._connection(Device()), 1)
    assert r._out is None


async def test_reconnect_backs_off_and_resets(voice, monkeypatch):
    """`voice` refusing: tried again after 1, 2, 4 ... s up to the cap; a connect that succeeds starts over at 1 s."""
    waits: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        if sys._getframe(1).f_code is relay.Relay.run.__code__:  # the relay's waits, not the keepalive's
            waits.append(seconds)
            if len(waits) == 7:
                r.url = f"{voice.url}/device/x"  # `voice` is back: the next try connects
        await real_sleep(0)

    class Device:
        async def send(self, data):
            pass

    monkeypatch.setattr(asyncio, "sleep", sleep)
    r = relay.Relay("x", voice.url)
    r.url = "http://not-a-websocket"  # refused at once (InvalidURI), as a down `voice` is after a while
    task = asyncio.create_task(r.run(Device()))
    await asyncio.wait_for(voice.connected.wait(), WAIT)
    await voice.up.close()
    while len(waits) < 8:
        await real_sleep(0.01)
    task.cancel()
    assert waits[:8] == [1, 2, 4, 8, 16, 30, 30, 1]
