"""Explicit async-process lifetime for reusable HTTP clients; one-shot calls remain self-contained."""

from contextlib import asynccontextmanager
from contextvars import ContextVar

import httpx

SILENCE_SECONDS = 120  # D-AV: a call that receives nothing this long is cut and retried, never given up
TIMEOUT = httpx.Timeout(SILENCE_SECONDS, pool=None)  # connect, read, write: silence, not total duration; a wait
# for a free connection is not silence (a search fetches a whole page at once), so it has no timeout
PROBE_TIMEOUT_SECONDS = 10  # a self-probe's answer; no answer means no `alive` beat
_clients: ContextVar[dict[str, httpx.AsyncClient] | None] = ContextVar("clark_http_clients", default=None)


@asynccontextmanager
async def scope():
    clients: dict[str, httpx.AsyncClient] = {}
    token = _clients.set(clients)
    try:
        yield
    finally:
        _clients.reset(token)
        for client in clients.values():
            await client.aclose()


@asynccontextmanager
async def borrow(name: str, factory):
    clients = _clients.get()
    if clients is None:
        async with factory() as client:
            yield client
    else:
        # No await between checking and creating: concurrent calls share the same client.
        if name not in clients:
            clients[name] = factory()
        yield clients[name]
