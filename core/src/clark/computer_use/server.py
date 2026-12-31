"""The `computer-use` listener on 127.0.0.1:CONTROL_PORT: `/control` for one controller at a
time (an Agent's device tools), `/alive` for the self-probe. Never published through the tunnel.

A controller proves itself with header `X-Clark-Key` = keyring `clark.core` `control.key` (read per connection: setup
may make it later); a request with an `Origin` header (a browser page) gets no socket at all. Close codes: 4003 a
wrong or missing key (device-link's REFUSED), 4409 a session is already open, 4400 a message that breaks the
contract. The emergency stop (`system_state.emergency_stop`) ends an open session and refuses new ones; until it has
been read (or while it cannot be) it counts as on."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from http import HTTPStatus
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from clark.common.config import control_key_ok
from clark.common.websocket_logging import quiet_alive
from clark.kernel import proc
from clark.kernel.live import follow_estop
from clark.protocol import contracts
from clark.screen.act import Desktop
from clark.screen.control import CONTROL_PORT, on_screen, serve_control

log = logging.getLogger(__name__)

HOST = "127.0.0.1"  # never published through the tunnel (D-CS)
REFUSED, BROKEN, BUSY = 4003, 4400, 4409
STOP_ATTEMPTS, STOP_ATTEMPT_SECONDS, STOP_RETRY_SECONDS = 3, 5, 1  # the owner's stop write (not a limit on use)
STOP_LOST = "The emergency stop the owner pressed (Ctrl+Copilot) did not reach the database. Set it in the Clark app."


class ComputerUse:
    def __init__(
        self,
        desktop: Desktop,
        stopped: asyncio.Event,
        on_stop: Callable[[], object],
        session=serve_control,
        screen=on_screen,
    ):
        self.desktop, self.stopped, self.on_stop, self.session, self.screen = desktop, stopped, on_stop, session, screen
        self.busy = False
        self._probe: asyncio.Future | None = None  # the one screen-thread round trip every waiting `/alive` shares

    async def process_request(self, connection: ServerConnection, request):
        path = urlsplit(request.path).path
        if path == "/alive":
            # through the screen thread: a hung UI Automation call stops the beat. Requests that come while one
            # is queued share it, so no caller can fill the screen thread's queue.
            probe = self._probe
            if probe is None or probe.done():
                probe = self._probe = asyncio.ensure_future(self.screen(_nothing))
            await asyncio.shield(probe)
            return connection.respond(HTTPStatus.OK, "alive\n")
        if path == "/control":
            return None
        return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")

    async def handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None  # the handshake is done
        if not control_key_ok(ws.request.headers):
            await ws.close(REFUSED, "wrong or missing X-Clark-Key")
            return
        if self.busy:
            await ws.close(BUSY, "a control session is open")
            return
        self.busy = True
        try:
            await self.session(lambda m: _send(ws, m), _receive(ws), self.desktop, self.stopped, self.on_stop)
        finally:
            self.busy = False


def _nothing() -> None:
    pass


async def _send(ws: ServerConnection, message: BaseModel | bytes) -> None:
    await ws.send(message if isinstance(message, bytes) else message.model_dump_json())


async def _receive(ws: ServerConnection) -> AsyncIterator[BaseModel]:
    """The controller's messages; ends when the socket closes, however it closes."""
    try:
        async for raw in ws:
            try:
                yield contracts.from_link.validate_json(raw)
            except ValidationError:
                await ws.close(BROKEN, "not a control message")
                return
    except ConnectionClosed:
        return


def listen(cu: ComputerUse, host: str = HOST, port: int = CONTROL_PORT):
    """The listener (an async context manager): no Origin allowed, no message size cap (D-Z)."""
    logging.getLogger("websockets.server").addFilter(quiet_alive)
    return ws_serve(cu.handler, host, port, process_request=cu.process_request, origins=[None], max_size=None)


async def _set_stop(db) -> bool:
    """Writes the emergency stop, a few tries with a timeout each (the owner pressed it: it must reach the database).
    False, reported to Core, when every try failed."""
    at = datetime.now(UTC).isoformat()  # the press, not the try that got through
    for attempt in range(STOP_ATTEMPTS):
        try:
            async with asyncio.timeout(STOP_ATTEMPT_SECONDS):
                await db.rpc("device_stop", p_set=True, p_at=at)
            return True
        except Exception:
            log.exception("computer-use: setting the emergency stop failed (try %s of %s)", attempt + 1, STOP_ATTEMPTS)
            await asyncio.sleep(STOP_RETRY_SECONDS)
    try:
        await proc.core_error(db, STOP_LOST)
    except Exception:
        log.exception("computer-use: reporting the lost emergency stop failed")
    return False


def stop_callback(
    db, stopped: asyncio.Event, loop: asyncio.AbstractEventLoop, writes: set[asyncio.Future] | None = None
) -> Callable[[], object]:
    """The hold's `on_stop` (called on the hold's thread: Ctrl+Copilot while Clark acts). Fails closed: the local
    `stopped` is set first, so control is refused at once; then the database write follows (`audit_estop` records
    it). `writes` holds the writes in flight; `follow_estop` keeps `stopped` set while any is."""
    writes = set() if writes is None else writes

    def write() -> None:
        stopped.set()
        task = asyncio.ensure_future(_set_stop(db))
        writes.add(task)
        task.add_done_callback(writes.discard)

    return lambda: loop.call_soon_threadsafe(write)


async def serve(db, desktop: Desktop, host: str = HOST, port: int = CONTROL_PORT) -> None:
    stopped = asyncio.Event()
    stopped.set()  # unknown until the first read: no session starts
    writes: set[asyncio.Future] = set()
    cu = ComputerUse(desktop, stopped, stop_callback(db, stopped, asyncio.get_running_loop(), writes))

    async with listen(cu, host, port) as server:
        bound = next(iter(server.sockets)).getsockname()[1]
        async with asyncio.TaskGroup() as tg:
            tg.create_task(follow_estop(db, stopped, hold=lambda: bool(writes)))
            tg.create_task(proc.self_probe("computer-use", [f"http://{host}:{bound}/alive"]))
