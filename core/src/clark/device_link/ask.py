"""`/ask/<device id>` on device-link's listener: one request to a connected phone and its answer (location, reply to
a notification, dismiss a notification, a file operation, measure the heart rate). Local only and keyed like `/control/`
(`control.refused`, `config.control_key_ok`).

The asker sends one `location_request`, `notification_reply`, `notification_dismiss`, `file_request` or
`health_measure`; it is forwarded to the device's socket and registered in `link.asks[request]`. The device's
`Location`, `NotificationResult`, `FileResult` or `HealthResult` for that request is sent back by `Link._queued`
(`answered`) and the asker's socket is closed. Within `ASK_SECONDS` without an answer the asker gets `{"error":
"timeout"}`; a device that is not connected gets `{"error": "offline"}` at once. An answer that comes after the waiter
left is dropped. Close
codes as
`/control/`: 4003 a wrong or missing key, 4400 not an ask message."""

import asyncio
import logging
import uuid

from pydantic import ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from clark.common.config import control_key_ok
from clark.device_link import control
from clark.protocol import contracts

log = logging.getLogger("clark.device_link")

PREFIX = "/ask/"
ASK_SECONDS = 30  # ruling 7: how long a request to the phone waits for its answer


async def _say(ws: ServerConnection, text: str) -> None:
    try:
        await ws.send(text)
        await ws.close()
    except ConnectionClosed:
        pass


async def serve(link, ws: ServerConnection, raw_id: str) -> None:
    """One ask, for its whole life. `link` is the `server.Link`."""
    assert ws.request is not None  # the handshake is done
    if not control_key_ok(ws.request.headers):
        await ws.close(control.REFUSED, "wrong or missing X-Clark-Key")
        return
    ws.protocol.max_size = None  # an authenticated socket has no size cap (D-Z)
    request = None
    try:
        async with asyncio.timeout(ASK_SECONDS):
            raw = await ws.recv()
            try:
                message = contracts.from_link.validate_json(raw)
            except ValidationError:
                message = None
            if not isinstance(message, contracts.ASKS):
                await ws.close(control.BROKEN, "not an ask message")
                return
            try:
                device_id = str(uuid.UUID(raw_id))
            except ValueError:
                device_id = None
            device = link.sockets.get(device_id)
            if device is None:
                await _say(ws, '{"error": "offline"}')
                return
            if message.request in link.asks:
                await _say(ws, '{"error": "duplicate"}')
                return
            request = message.request
            link.asks[request] = (ws, device_id)
            try:
                await device.send(raw)
            except ConnectionClosed:
                await _say(ws, '{"error": "offline"}')
                return
            await ws.wait_closed()  # `answered` closes it
    except TimeoutError:
        if request is not None and link.asks.get(request, (None,))[0] is ws:
            del link.asks[request]  # before the asker hears it: an answer from now on is late
        await _say(ws, '{"error": "timeout"}')
    except ConnectionClosed:
        pass
    finally:
        if request is not None and link.asks.get(request, (None,))[0] is ws:
            del link.asks[request]


async def answered(link, message, device_id: str) -> None:
    """The device's `Location`, `NotificationResult`, `FileResult` or `HealthResult`: to the asker waiting for that
    device, else dropped (late, or from another device)."""
    waiter = link.asks.get(message.request)
    if waiter is None or waiter[1] != device_id:
        log.info("a late or foreign %s answer was dropped", message.type)
        return
    ws = link.asks.pop(message.request)[0]
    await _say(ws, message.model_dump_json(exclude={"seq"}))
