"""ui-api in-process on a free port, against the real tables (marker db). The hosted project is a test ES256 key; the
shared `devices.auth` setting is never written (the api's `auth()` is replaced)."""

import asyncio
import dataclasses
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from clark.common import hosted
from clark.kernel import live, proc
from clark.protocol import ui
from clark.ui_api import ops, server, views

pytestmark = pytest.mark.db
URL = "https://example.supabase.co"
OWNER = str(uuid.uuid4())
KEY = ec.generate_private_key(ec.SECP256R1())
WAIT = 20  # test-only bound on waiting for the server (Realtime wake-ups included)
REMOVED_AT = (
    datetime.now(UTC) + timedelta(hours=1)
).isoformat()  # after every sign-in here, whatever the DB clock says


class FakeJwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": KEY.public_key()})()


def token(sub=OWNER) -> str:
    claims = {
        "sub": sub,
        "aud": "authenticated",
        "aal": "aal2",
        "exp": int(time.time()) + 3600,
        "amr": [{"method": "totp", "timestamp": int(time.time())}],
    }
    return jwt.encode(claims, KEY, algorithm="ES256", headers={"kid": "k1"})


@pytest.fixture
async def api(db, monkeypatch):
    monkeypatch.setattr(proc, "alive", lambda name: None)
    api = server.Api(db, verifier=lambda url: hosted.Verifier(url, jwks=FakeJwks()), seal_key=lambda: "KEY")

    async def auth():
        return {"url": URL, "publishable_key": None, "owner_user_id": OWNER}

    api.auth = auth
    task = asyncio.create_task(server.serve(db, port=0, api=api))
    await asyncio.wait_for(api.listening.wait(), WAIT)
    yield api
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await db.delete("heartbeats", kind="process", id="ui-api-test")


def hello(**extra) -> str:
    return json.dumps(
        {"type": "hello", "token": token(), "device_id": str(uuid.uuid4()), "protocol": ui.UI_PROTOCOL, **extra}
    )


async def opened(api):
    ws = await connect(f"ws://127.0.0.1:{api.port}/ui")
    await ws.send(hello())
    welcome = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    return ws, welcome


async def watching_status(api):
    """A socket that watches `status` and has its first snapshot."""
    ws, _ = await opened(api)
    request = uuid.uuid4()
    await ws.send(ui.Watch(request=request, view="status", args={}).model_dump_json())
    first = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    assert first.type == "view" and first.request == request
    return ws


async def until(ws, seen) -> None:
    """Reads snapshots until `seen(data)`; the caller bounds it with WAIT."""
    while not seen(ui.api_message.validate_json(await ws.recv()).data):
        pass


def status_view(monkeypatch, **changes) -> None:
    """`status` with one of its two wake rules taken away, so a test sees the other alone."""
    monkeypatch.setattr(views, "VIEWS", {"status": dataclasses.replace(views.VIEWS["status"], **changes)})


async def test_alive(api):
    async with httpx.AsyncClient() as http:
        assert (await http.get(f"http://127.0.0.1:{api.port}/alive")).text == "alive\n"


async def test_welcome_carries_the_seal_key(api):
    ws, welcome = await opened(api)
    assert welcome == ui.Welcome(seal_key="KEY")
    await ws.close()


async def test_a_watch_message_adds_no_realtime_binding(api, db):
    """Every table a view reads is watched once, from the start; navigation never rebuilds the channel."""
    ws = await watching_status(api)
    tables = {table for spec in views.VIEWS.values() for table in spec.tables}
    assert sorted(w.table for w in live._hub(db).watchers) == sorted(tables)  # one per table, none per watch
    await ws.close()


async def test_another_protocol_is_told_to_update(api):
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(protocol="99.0.0"))
        with pytest.raises(ConnectionClosed) as e:
            while True:
                await asyncio.wait_for(ws.recv(), WAIT)
        assert e.value.rcvd.code == ui.OUTDATED


async def test_not_the_owner_is_refused(api):
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(token=token(sub=str(uuid.uuid4()))))
        with pytest.raises(ConnectionClosed) as e:
            while True:
                await asyncio.wait_for(ws.recv(), WAIT)
        assert e.value.rcvd.code == ui.REFUSED


async def test_a_call_is_answered_by_its_request(api):
    ws, _ = await opened(api)
    request = uuid.uuid4()
    await ws.send(ui.Call(request=request, op="audit.page", args={"limit": 1}).model_dump_json())
    answer = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    assert answer.request == request and answer.ok and len(answer.data["rows"]) <= 1
    await ws.close()


async def test_the_status_view_lists_the_processes(api):
    ws, _ = await opened(api)
    await ws.send(ui.Watch(request=uuid.uuid4(), view="status", args={}).model_dump_json())
    first = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    assert "supervisor" in [p["name"] for p in first.data["processes"]]
    await ws.close()


async def test_status_is_read_again_on_its_interval(api, db, monkeypatch):
    status_view(monkeypatch, tables=(), every=0.2)  # no table wakes it: only the interval can show the new beat
    ws = await watching_status(api)
    await db.upsert("heartbeats", {"kind": "process", "id": "ui-api-test", "at": "now"})
    await asyncio.wait_for(until(ws, lambda data: "ui-api-test" in [p["name"] for p in data["processes"]]), WAIT)
    await ws.close()


async def test_status_is_sent_again_when_one_of_its_tables_changes(api, db, monkeypatch):
    status_view(monkeypatch, every=None)  # no interval: only a wake of its tables can show the new task
    ws = await watching_status(api)
    agent = await db.insert("agents", {"slug": f"t-ui-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
    task = await db.insert("tasks", {"agent_id": agent["id"], "title": "ui-api-test"})
    try:
        await asyncio.wait_for(until(ws, lambda data: task["id"] in [t["id"] for t in data["tasks"]]), WAIT)
    finally:
        await db.delete("tasks", id=task["id"])
        await db.delete("agents", id=agent["id"])
    await ws.close()


async def test_an_unknown_view_is_answered_invalid(api):
    ws, _ = await opened(api)
    request = uuid.uuid4()
    await ws.send(ui.Watch(request=request, view="nope", args={}).model_dump_json())
    answer = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    assert (answer.type, answer.ok, answer.code) == ("result", False, "invalid")
    await ws.close()


async def test_the_feed_sends_only_what_changed(api, db):
    ws, _ = await opened(api)
    request = uuid.uuid4()
    await ws.send(ui.Watch(request=request, view="feed", args={}).model_dump_json())
    first = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
    assert first.type == "feed" and first.state is not None
    core = await db.core()
    row = await db.insert("messages", {"to_agent": core["id"], "body": "ui-api feed test"})
    try:

        async def the_new_row():
            while True:
                feed = ui.api_message.validate_json(await ws.recv())
                if any(i["id"] == row["id"] for i in feed.items):
                    return feed

        feed = await asyncio.wait_for(the_new_row(), WAIT)
        assert [i["id"] for i in feed.items] == [row["id"]]  # nothing else changed
    finally:
        await db.delete("message_content", id=row["id"])
    await ws.close()


async def refused(ws) -> tuple[int, str]:
    """Reads until the close; its code and reason."""
    with pytest.raises(ConnectionClosed) as e:
        while True:
            await asyncio.wait_for(ws.recv(), WAIT)
    return e.value.rcvd.code, e.value.rcvd.reason


@pytest.fixture
async def device(db):
    row = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "t-ui", "platform": "windows"})
    yield row["id"]
    await db.delete("devices", id=row["id"])
    await db.delete("removed_devices", id=row["id"])


async def test_a_removed_devices_open_connection_is_closed(api, db, device):
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(device_id=device))
        await asyncio.wait_for(ws.recv(), WAIT)  # welcome
        await db.upsert("removed_devices", {"id": device, "removed_at": REMOVED_AT})
        await db.delete("devices", id=device)
        assert await refused(ws) == (ui.REFUSED, "removed")


async def test_a_renewal_of_a_removed_device_is_refused(api, db, device, monkeypatch):
    async def no_drop():  # the first join and the fixture's insert wake `devices`: only the renewal may refuse here
        pass

    monkeypatch.setattr(api, "_drop_removed", no_drop)
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(device_id=device))
        await asyncio.wait_for(ws.recv(), WAIT)
        renewed = token()
        await db.upsert("removed_devices", {"id": device, "removed_at": REMOVED_AT})
        await ws.send(ui.Auth(token=renewed).model_dump_json())
        assert await refused(ws) == (ui.REFUSED, "removed")


async def test_a_removed_device_that_ignores_the_close_is_served_nothing_more(api, db, device, monkeypatch):
    ran = []

    async def run(db, call, caller):
        ran.append(call.op)
        return ui.Outcome(request=call.request, ok=False, code="failed", message="")

    monkeypatch.setattr(server.ops, "run", run)
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(device_id=device))
        await asyncio.wait_for(ws.recv(), WAIT)
        (served,) = api.sockets
        served.close_timeout = 1  # how long the server waits for the answer that never comes
        ws.transport.pause_reading()  # the client never sees the close, so it never answers it
        try:
            await db.upsert("removed_devices", {"id": device, "removed_at": REMOVED_AT})
            await db.delete("devices", id=device)
            async with asyncio.timeout(WAIT):
                while served.state is State.OPEN:
                    await asyncio.sleep(0.01)
            await ws.send(ui.Call(request=uuid.uuid4(), op="audit.page", args={"limit": 1}).model_dump_json())
            await asyncio.wait_for(served.wait_closed(), WAIT)
        finally:
            ws.transport.resume_reading()
    assert ran == []


async def test_a_missing_device_row_alone_closes_nothing(api, db, device, monkeypatch):
    """Design R3: the UI may be connected before its device row exists; only a tombstone closes it."""
    looked, drop = asyncio.Event(), api._drop_removed

    async def drop_seen():
        await drop()
        looked.set()

    monkeypatch.setattr(api, "_drop_removed", drop_seen)
    async with connect(f"ws://127.0.0.1:{api.port}/ui") as ws:
        await ws.send(hello(device_id=device))
        await asyncio.wait_for(ws.recv(), WAIT)
        await db.delete("devices", id=device)
        looked.clear()
        for w in live._hub(db).watchers:
            if w.table == "devices":
                w.signal()
        await asyncio.wait_for(looked.wait(), WAIT)
        request = uuid.uuid4()
        await ws.send(ui.Call(request=request, op="audit.page", args={"limit": 1}).model_dump_json())
        answer = ui.api_message.validate_json(await asyncio.wait_for(ws.recv(), WAIT))
        assert answer.request == request and answer.ok


def test_a_view_says_why_in_the_words_written_for_the_owner():
    assert server.view_error(ops.OpError("failed", "memory is not running")) == "failed: memory is not running"
    assert "secret" not in server.view_error(ValueError("secret"))
