import asyncio
from uuid import uuid4

import httpx
import pytest
from postgrest.exceptions import APIError
from websockets.exceptions import ConnectionClosedOK

from clark.device_link import server
from clark.device_link.server import Link
from clark.protocol.contracts import Fcm, ReadCritical, State


async def test_a_database_failure_never_advances_ack():
    sent = []

    class Db:
        async def rpc(self, *args, **kwargs):
            raise APIError({"code": "40001", "message": "temporary failure", "details": None, "hint": None})

    link = Link(Db())
    ws = object()
    link.last_seq[ws] = 0
    link.queues[ws] = str(uuid4())

    async def send(*args):
        sent.append(args)

    link._send = send
    with pytest.raises(APIError):
        await link._queued(ws, "device", ReadCritical(seq=1, id=uuid4()))
    assert link.last_seq[ws] == 0
    assert not sent


class Ws:
    def __init__(self):
        self.closed = asyncio.Event()

    async def wait_closed(self):
        await self.closed.wait()


async def test_a_transport_error_is_tried_again_in_order_before_any_ack(monkeypatch):
    monkeypatch.setattr(server, "WRITE_RETRY_SECONDS", (0, 0))
    accepted, sent = [], []

    class Db:
        calls = 0

        async def rpc(self, name, **kw):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectError("the database restarts")
            accepted.append(kw["p_message"]["seq"])
            return {"outcome": "accepted"}

    link, ws, todo = Link(Db()), Ws(), asyncio.Queue()
    link.last_seq[ws], link.queues[ws] = 0, str(uuid4())

    async def send(ws, message):
        sent.append(message.seq)

    link._send = send
    for message in (ReadCritical(seq=1, id=uuid4()), ReadCritical(seq=2, id=uuid4()), None):
        todo.put_nowait(message)
    await link._write_all(ws, "device", todo)
    assert accepted == [1, 2] and sent == [1, 2] and link.last_seq[ws] == 2


async def test_the_end_of_a_connection_ends_the_wait_and_the_retries(monkeypatch):
    monkeypatch.setattr(server, "WRITE_RETRY_SECONDS", (30, 30))
    tried = asyncio.Event()
    calls = []

    class Db:
        async def rpc(self, name, **kw):
            calls.append(name)
            tried.set()
            raise httpx.ConnectError("down")

    link, ws, todo = Link(Db()), Ws(), asyncio.Queue()
    link.last_seq[ws], link.queues[ws] = 0, str(uuid4())
    todo.put_nowait(ReadCritical(seq=1, id=uuid4()))
    writing = asyncio.create_task(link._write_all(ws, "device", todo))
    await tried.wait()
    ws.closed.set()
    await asyncio.wait_for(writing, 2)
    assert len(calls) == 1 and link.last_seq[ws] == 0


@pytest.mark.parametrize("newer", [True, False])
async def test_a_superseded_connection_writes_its_token_but_no_state(newer):
    written = []

    class Db:
        async def update(self, table, values, **kw):
            written.append("fcm")

    link, ws, todo = Link(Db()), Ws(), asyncio.Queue()

    async def changed(device_id, message):
        written.append("state")
        return True

    link.state.changed = changed
    link.devices[ws] = {"id": "device"}
    if newer:  # else none: the connection just ended, and what came before its end is still written
        link.sockets["device"] = Ws()
    for message in (State(earphones=True), Fcm(token="t"), None):
        todo.put_nowait(message)
    await link._write_all(ws, "device", todo)
    assert written == (["fcm"] if newer else ["state", "fcm"])


async def test_what_came_before_the_end_is_written_after_an_ack_that_cannot_be_sent():
    written, acks = [], []

    class Db:
        async def rpc(self, name, **kw):
            written.append(kw["p_message"]["seq"])
            return {"outcome": "applied"}

        async def update(self, table, values, **kw):
            written.append("fcm")

    link, ws, todo = Link(Db()), Ws(), asyncio.Queue()
    link.last_seq[ws], link.queues[ws] = 0, str(uuid4())
    link.devices[ws] = {"id": "device"}

    async def changed(device_id, message):
        written.append("state")
        return True

    async def send(ws, message):
        assert message.seq in written  # stored before it is acknowledged
        acks.append(message.seq)
        raise ConnectionClosedOK(None, None)

    link.state.changed, link._send = changed, send
    ws.closed.set()
    for message in (
        ReadCritical(seq=1, id=uuid4()),
        State(earphones=True),
        Fcm(token="t"),
        ReadCritical(seq=2, id=uuid4()),
        None,
    ):
        todo.put_nowait(message)
    await asyncio.wait_for(link._write_all(ws, "device", todo), 2)
    assert written == [1, "state", "fcm", 2] and acks == [1, 2] and link.last_seq[ws] == 2
