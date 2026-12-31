"""The trigger HTTP listener (D-AL): the Cloudflare tunnel maps `^/hooks/` on the public host to this port with the
path unchanged. An asyncio server on the process loop, one request per connection; a failure answers 503 so Google
and webhook senders retry. The path, trigger and token are checked before any body is read."""

import asyncio
import contextlib
import hashlib
import hmac
import logging
import re
import tempfile
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

import keyring

from clark.trigger import calendar, events, store

log = logging.getLogger("clark.trigger.hooks")

PORT = 56326  # constraints: the trigger listener's port
WEBHOOK = "/hooks/w/"
WEBHOOK_UNVERIFIED_BYTES = 1024 * 1024  # an HMAC body not yet verified spools to disk above this size
# Two bounds of this size; what is over one waits, none is refused. Clark's own work (`admit`, `deliver`) done at once:
# no sender is waited for in it, so a slow one keeps nobody out. And HMAC bodies read at once: their sender is not
# verified until the body has ended, and each may fill a spool. A head and a token webhook's body count in neither.
HOOK_CONNECTIONS = 16
HOOK_SILENCE_SECONDS = 120  # a connection silent this long is cut (security bound; a slow sender is never cut)
HEADER_LINES = 100  # more header lines than this is a bad request (as http.server)
LINE_BYTES = 64 * 1024  # a longer request, header or chunk-size line is a bad request
PIECE = 64 * 1024
_HEX = re.compile(rb"[0-9A-Fa-f]+")


def _chunk_size(line: bytes) -> int:
    """A chunk-size line: hex digits only (int() would also take a sign, `0x`, `_` and spaces), extensions dropped."""
    size = line.split(b";")[0].strip()
    if not _HEX.fullmatch(size):
        raise ValueError(size)
    return int(size, 16)


@dataclass
class Gate:
    """What `admit` learned before the body was read."""

    trigger: dict
    secret: str = field(repr=False)
    auth: str | None
    headers: dict[str, str]


@dataclass
class Route:
    # before the body is read; an int is the reply
    admit: Callable[[str, dict[str, str]], Coroutine[Any, Any, Gate | int]]
    deliver: Callable[[Gate, bytes], Coroutine[Any, Any, int]]


class _Request:
    """Reads one request off a connection; every read is cut after HOOK_SILENCE_SECONDS without a byte."""

    def __init__(self, reader: asyncio.StreamReader):
        self.reader = reader

    async def _silent(self, read: Coroutine[Any, Any, bytes]) -> bytes:
        return await asyncio.wait_for(read, HOOK_SILENCE_SECONDS)

    async def line(self) -> bytes:
        try:
            return await self._silent(self.reader.readuntil(b"\n"))
        except asyncio.IncompleteReadError as e:
            return e.partial  # EOF: what came, possibly nothing
        except asyncio.LimitOverrunError as e:
            raise ValueError("line too long") from e

    async def head(self) -> tuple[str, str, dict[str, str]]:
        """(method, path, headers with lower-case names); ValueError for a malformed head."""
        method, target, _version = (await self.line()).decode("latin-1").split()
        headers = {}
        for _ in range(HEADER_LINES + 1):
            text = (await self.line()).decode("latin-1").rstrip("\r\n")
            if not text:
                return method, urlsplit(target).path, headers
            name, value = text.split(":", 1)
            headers[name.strip().lower()] = value.strip()
        raise ValueError("too many headers")

    async def _read(self, n: int) -> bytes:
        piece = await self._silent(self.reader.read(n))
        if not piece:
            raise ValueError("truncated")
        return piece

    async def pieces(self, headers: dict[str, str]) -> AsyncIterator[bytes]:
        """The body in pieces of at most PIECE bytes; ValueError when its framing is wrong."""
        if "chunked" in headers.get("transfer-encoding", "").lower():
            while size := _chunk_size(await self.line()):
                while size:
                    piece = await self._read(min(size, PIECE))
                    size -= len(piece)
                    yield piece
                await self.line()  # the CRLF after the chunk
            while (await self.line()).strip():  # trailers
                pass
            return
        length = int(headers.get("content-length") or 0)
        if length < 0:
            raise ValueError(length)
        while length:
            piece = await self._read(min(length, PIECE))
            length -= len(piece)
            yield piece

    async def body(self, gate: Gate) -> bytes | None:
        """The whole body. With HMAC auth it is hashed while it is spooled, and None means a wrong signature."""
        if gate.auth == "token":  # checked in admit
            return b"".join([piece async for piece in self.pieces(gate.headers)])
        mac = hmac.new(gate.secret.encode(), digestmod=hashlib.sha256)
        with tempfile.SpooledTemporaryFile(max_size=WEBHOOK_UNVERIFIED_BYTES) as spool:  # closed: file deleted
            async for piece in self.pieces(gate.headers):
                mac.update(piece)
                spool.write(piece)
            sent = gate.headers.get("x-clark-signature", "").removeprefix("sha256=")
            if not hmac.compare_digest(sent.encode(), mac.hexdigest().encode()):
                return None
            spool.seek(0)
            return spool.read()


async def _answer(
    route: Route, request: _Request, work: asyncio.Semaphore, unverified: asyncio.Semaphore
) -> int | None:
    """The reply's status for one request; None when the connection went silent or closed (no reply then)."""
    try:
        method, path, headers = await request.head()
    except TimeoutError:
        return None
    except ValueError:
        return 400
    if method != "POST":  # only POST is served
        return 404
    try:
        async with work:
            gate = await route.admit(path, headers)
        if isinstance(gate, int):  # refused or answered: the body is never read
            return gate
        try:
            async with contextlib.nullcontext() if gate.auth == "token" else unverified:
                body = await request.body(gate)
        except ValueError:  # the body's end is unknown
            return 400
        if body is None:
            return 404
        async with work:
            return await route.deliver(gate, body)
    except TimeoutError:
        return None
    except Exception:
        log.exception("handling %s failed", path)
        return 503


async def serve(route: Route, port: int = PORT) -> asyncio.Server:
    """Listens on 127.0.0.1. `route.admit(path, headers)` gets header names in lower case. One request per
    connection, then the connection is closed."""
    work, unverified = asyncio.Semaphore(HOOK_CONNECTIONS), asyncio.Semaphore(HOOK_CONNECTIONS)

    async def connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status = await _answer(route, _Request(reader), work, unverified)
            if status is not None:
                phrase = HTTPStatus(status).phrase
                writer.write(f"HTTP/1.1 {status} {phrase}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                await writer.drain()
        except (ConnectionError, TimeoutError):  # the sender went away or stopped reading
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    return await asyncio.start_server(connection, "127.0.0.1", port, limit=LINE_BYTES, reuse_address=False)


def route(db) -> Route:
    """`/hooks/calendar` and `/hooks/w/<id>` (D-AP). Every refusal is the same empty 404."""

    async def admit(path: str, headers: dict[str, str]) -> Gate | int:
        if path == "/hooks/calendar":
            return await calendar.on_notification(db, headers)
        if not path.startswith(WEBHOOK):
            return 404
        trigger_id = path.removeprefix(WEBHOOK)
        try:
            store.check_id(trigger_id)
        except store.TriggerError:
            return 404
        rows = await db.select("triggers", id=trigger_id)
        if not rows or rows[0]["kind"] != "webhook" or not rows[0]["enabled"]:
            return 404
        secret = keyring.get_password(store.KEYRING_SERVICE, store.secret_name(trigger_id))
        if not secret:
            return 404
        auth = rows[0]["spec"].get("auth")
        if auth == "token" and not hmac.compare_digest(headers.get("x-clark-token", "").encode(), secret.encode()):
            return 404
        return Gate(rows[0], secret, auth, headers)

    async def deliver(gate: Gate, body: bytes) -> int:
        """202 when the event is written (or was already written for this delivery)."""
        dedup = gate.headers.get("x-clark-delivery") or hashlib.sha256(body).hexdigest()
        content_type = gate.headers.get("content-type", "")
        text = f"Webhook {gate.trigger['id']}\n{content_type}\n{body.decode('utf-8', errors='replace')}"
        await events.emit(db, gate.trigger, dedup=dedup, body=text, payload={"content_type": content_type})
        return 202

    return Route(admit, deliver)


async def listening(db) -> None:
    """Serves until the process stops."""
    server = await serve(route(db))
    async with server:
        await server.serve_forever()
