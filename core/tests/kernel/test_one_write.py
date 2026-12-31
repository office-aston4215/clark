import asyncio
import contextlib
import re
from unittest.mock import AsyncMock

import httpcore

from clark.common.config import Config
from clark.kernel.db import Db
from clark.kernel.one_write import CONNECTIONS, one_write_client

ANSWER = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n[]"


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self):
        self.writes: list[bytes] = []

    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)

    async def read(self, max_bytes, timeout=None):
        return ANSWER

    async def aclose(self):
        pass


async def _connect(api_url: str) -> Db:
    return await Db.connect(Config("local", api_url, "", "key", f"{api_url}/auth/v1"), "test")


async def test_local_requests_leave_in_one_write(monkeypatch):
    """Headers and body in two writes cost 40 ms each through wslrelay.exe (docs/environment.md)."""
    stream = _Stream()
    monkeypatch.setattr("httpcore.AnyIOBackend.connect_tcp", AsyncMock(return_value=stream))
    db = await _connect("http://127.0.0.1:1")
    await db.rpc("db_now", a=1)
    await db.update("t", {"a": 1}, id=1)
    await db.select("t")
    assert [w.split(b" ")[0] for w in stream.writes] == [b"POST", b"PATCH", b"GET"]
    assert stream.writes[0].endswith(b'\r\n\r\n{"a":1}')
    assert db.client.postgrest.session.timeout.read == 120  # supabase-py's own, not httpx's 5 s


async def test_hosted_keeps_the_stock_client():
    """HTTP/2 over TLS reads and writes at once: joined writes would deadlock there."""
    db = await _connect("https://example.supabase.co")
    assert db.client.options.httpx_client is None


@contextlib.asynccontextmanager
async def _served():
    """A client on a keep-alive server of our own that answers after 5 ms, its pool and the connections accepted."""
    accepted = []

    async def serve(reader, writer):
        accepted.append(writer)
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while head := await reader.readuntil(b"\r\n\r\n"):
                if length := re.search(rb"content-length: (\d+)", head, re.IGNORECASE):
                    await reader.readexactly(int(length[1]))
                await asyncio.sleep(0.005)
                writer.write(ANSWER[:-2])  # headers and body apart: a cancel may land between them
                await asyncio.sleep(0)
                writer.write(ANSWER[-2:])
        writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server, one_write_client() as client:
        yield client, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/", client._transport._pool, accepted


async def test_a_cancelled_request_leaves_its_connection_usable():
    """httpcore keeps the slot of a request cancelled at the wrong moment for good: 38 of ui-api's 100 were lost in two
    days, and each request then waited in a queue for the rest (2026-12-26)."""
    async with _served() as (client, url, pool, _):
        for steps in range(60):  # a cancel at every step of a request, on new and on kept connections
            tasks = [asyncio.create_task(client.get(url)) for _ in range(30)]
            for _ in range(steps):
                await asyncio.sleep(0)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        async with asyncio.timeout(10):  # what was under way ends; a slot lost for good never does
            while pool._requests or any(not (c.is_idle() or c.is_closed()) for c in pool.connections):
                await asyncio.sleep(0.01)
        assert (await client.get(url)).json() == []


async def test_a_burst_keeps_its_connections():
    """Past `max_keepalive_connections` httpcore 1.0.9 closes every connection after one answer (its #1000), and its
    queue is walked over every connection at each request: a burst waits outside the pool instead."""
    async with _served() as (client, url, pool, accepted):
        burst = [asyncio.create_task(client.get(url)) for _ in range(300)]
        await asyncio.sleep(0.02)
        assert len(pool._requests) <= CONNECTIONS
        await asyncio.gather(*burst)
        await asyncio.gather(*(client.get(url) for _ in range(300)))
        assert len(accepted) <= CONNECTIONS


async def test_a_large_body_gets_a_connection_of_its_own():
    """wslrelay.exe passes a request on 16 KiB at a time, and on a connection in use the rest waits 40 ms for the first
    part's delayed ACK (docs/environment.md); a new connection is acknowledged at once."""
    async with _served() as (client, url, _, accepted):
        for _ in range(3):
            await client.post(url, content=b"x" * 1000)
        assert len(accepted) == 1  # small requests keep theirs
        for _ in range(2):
            await client.post(url, content=b"x" * 20_000)
        assert len(accepted) == 3
        await client.post(url, content=b"x" * 1000)
        assert len(accepted) == 3  # and the kept one is still there
