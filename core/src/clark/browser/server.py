"""The `browser` listener on 127.0.0.1:BROWSER_PORT: `/browser` takes one operation per socket from an Agent's browser
tools, `/alive` is the self-probe. Never published through the tunnel.

An Agent proves itself as a controller does to `computer-use`: header `X-Clark-Key` = keyring `clark.core`
`control.key`; a request with an `Origin` header (a web page, in this browser or another) gets no socket at all. The
request is `{"agent", "op", "args"}`, the answer `{"text", "page", "image", "code", "effect"}` (`code` null: done).
A closed socket (the Agent's turn was cancelled) ends the operation; so does the emergency stop, which counts as on
until it has been read."""

import asyncio
import base64
import contextlib
import json
import logging
from http import HTTPStatus

from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from clark.browser import BROWSER_PORT
from clark.browser.answers import Answer, Refused
from clark.browser.engine import Engine
from clark.browser.live import Live
from clark.common.config import config_path, control_key_ok
from clark.common.websocket_logging import quiet_alive
from clark.kernel import proc
from clark.kernel.live import follow_estop

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
REFUSED = 4003
OPS = frozenset(
    {
        "open",
        "read",
        "click",
        "type",
        "key",
        "scroll",
        "upload",
        "download",
        "screenshot",
        "tabs",
        "dialog",
        "credential",
        "owner",
    }
)


class BrowserServer:
    def __init__(self, engine: Engine, stopped: asyncio.Event):
        self.engine, self.stopped = engine, stopped

    async def process_request(self, connection: ServerConnection, request):
        if request.path == "/alive":
            return connection.respond(HTTPStatus.OK, "alive\n")
        return None if request.path == "/browser" else connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")

    async def _operation(self, raw: str | bytes) -> dict:
        try:
            m = json.loads(raw)
            agent, op, args = m["agent"], m["op"], m["args"]
            if op not in OPS or not isinstance(agent, str) or not isinstance(args, dict):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return {"text": "Not a browser operation.", "code": "invalid_arguments", "effect": "none"}
        try:
            answer: Answer = await self.engine.run(agent, op, args)
        except Refused as e:
            return {"text": e.text, "page": e.detail, "code": e.code, "effect": e.effect}
        except Exception as e:  # noqa: BLE001 - its text may hold what was typed: the type alone is logged
            log.error("browser: %s failed: %s", op, type(e).__name__)
            return {"text": f"The browser failed ({type(e).__name__}).", "code": "browser_error", "effect": "unknown"}
        return {
            "text": answer.text,
            "page": answer.page,
            "code": None,
            "effect": "completed",
            "image": base64.b64encode(answer.image).decode() if answer.image else None,
        }

    async def handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None  # the handshake is done
        if not control_key_ok(ws.request.headers):
            await ws.close(REFUSED, "wrong or missing X-Clark-Key")
            return
        try:
            raw = await ws.recv()
        except ConnectionClosed:
            return
        stopped = {"text": "The emergency stop is on.", "code": "stopped", "effect": "none"}
        if self.stopped.is_set():
            result = stopped
        else:
            work = asyncio.ensure_future(self._operation(raw))
            ends = [asyncio.ensure_future(self.stopped.wait()), asyncio.ensure_future(ws.wait_closed())]
            try:
                await asyncio.wait({work, *ends}, return_when=asyncio.FIRST_COMPLETED)
                result = work.result() if work.done() else stopped | {"effect": "unknown"}
            finally:
                for task in (work, *ends):
                    task.cancel()
                await asyncio.gather(work, *ends, return_exceptions=True)
        with contextlib.suppress(ConnectionClosed):
            await ws.send(json.dumps(result, ensure_ascii=False))


def listen(server: BrowserServer, host: str = HOST, port: int = BROWSER_PORT):
    logging.getLogger("websockets.server").addFilter(quiet_alive)
    return ws_serve(server.handler, host, port, process_request=server.process_request, origins=[None], max_size=None)


async def main(db) -> None:
    stopped = asyncio.Event()
    stopped.set()  # unknown until the first read
    # Beside config.json, not in the data folder: that may be on exFAT, which has no owner-only access (as D-EK's
    # homes).
    engine = Engine(config_path().parent / "browser")
    try:
        async with listen(BrowserServer(engine, stopped)), asyncio.TaskGroup() as tg:
            tg.create_task(follow_estop(db, stopped))
            tg.create_task(Live(engine).run())
            tg.create_task(proc.self_probe("browser", [f"http://{HOST}:{BROWSER_PORT}/alive"]))
    finally:
        await engine.close()
