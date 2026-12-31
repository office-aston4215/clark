"""The HTTP client of the local Supabase. It sends each request's headers and body in one write: httpcore sends them in
two; through wslrelay.exe the second then waits about 40 ms for the first one's delayed ACK (docs/environment.md). And
it keeps httpcore's connection pool small and whole (`_Transport`)."""

import asyncio
import contextlib

import httpcore
import httpx
from postgrest.constants import DEFAULT_POSTGREST_CLIENT_TIMEOUT

CONNECTIONS = 20  # requests at once per process; httpx's own default of connections kept alive
LARGE_BYTES = 14 * 1024  # a body from this size may, with its headers, pass the 16 KiB the relay hands on at a time


class _Stream(httpcore.AsyncNetworkStream):
    """Holds writes until the next read. Only for plain HTTP/1.1, where every write of a request precedes its first
    read; HTTP/2 reads and writes at once and would wait forever."""

    def __init__(self, inner: httpcore.AsyncNetworkStream):
        self._inner, self._held, self._write_timeout = inner, b"", None

    async def write(self, buffer, timeout=None):
        self._held += buffer
        self._write_timeout = timeout

    async def read(self, max_bytes, timeout=None):
        if self._held:
            held, self._held = self._held, b""
            with contextlib.suppress(
                httpcore.WriteError
            ):  # as httpcore does: the server may have answered before it closed; the read tells
                await self._inner.write(held, self._write_timeout)
        return await self._inner.read(max_bytes, timeout)

    async def aclose(self):
        await self._inner.aclose()

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)


class _Backend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: httpcore.AsyncNetworkBackend):
        self._inner = inner

    async def connect_tcp(self, *args, **kwargs):
        return _Stream(await self._inner.connect_tcp(*args, **kwargs))

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


class _Transport(httpx.AsyncHTTPTransport):
    """httpcore 1.0.9's pool, kept from its two faults. A request cancelled between two of its steps leaves its
    connection in the pool for good, neither free nor closed: so a request, its answer's body included, always runs to
    its end, and only its caller stops waiting. And every request walks the pool's queue times its connections, while
    more connections than may be kept alive closes each after one answer: so the queue is here, not in the pool.

    A large request goes over a new connection: the relay hands it on in parts, and on a connection in use the last
    part waits about 40 ms for the delayed ACK of the one before; Linux acknowledges a new connection at once."""

    def __init__(self):
        super().__init__(limits=httpx.Limits(max_connections=CONNECTIONS, max_keepalive_connections=CONNECTIONS))
        self._new = httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=CONNECTIONS, max_keepalive_connections=0)
        )
        for pool in (
            self._pool,
            self._new._pool,
        ):  # httpx 0.28 takes no network backend (pinned, as in connectors/web_guard.py)
            pool._network_backend = _Backend(pool._network_backend)  # pyright: ignore[reportAttributeAccessIssue]
        self._free = asyncio.Semaphore(CONNECTIONS)
        self._running: set[asyncio.Task] = set()  # the loop itself holds a task only weakly

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async with self._free:
            task = asyncio.create_task(self._whole(request))
            self._running.add(task)
            task.add_done_callback(self._running.discard)
            return await asyncio.shield(task)

    async def _whole(self, request: httpx.Request) -> httpx.Response:
        large = int(request.headers.get("Content-Length", 0)) >= LARGE_BYTES
        response = await (self._new if large else super()).handle_async_request(request)
        try:
            body = b"".join([part async for part in response.stream])  # pyright: ignore[reportGeneralTypeIssues]
        finally:
            await response.aclose()
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=httpx.ByteStream(body),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._new.aclose()
        await super().aclose()


def one_write_client() -> httpx.AsyncClient:
    """For a loopback http:// URL only. Otherwise set up as supabase-py's own client."""
    return httpx.AsyncClient(transport=_Transport(), follow_redirects=True, timeout=DEFAULT_POSTGREST_CLIENT_TIMEOUT)
