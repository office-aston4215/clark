"""`/control/<device id>` on device-link's listener: one controller (an Agent's device tools)
drives one connected device through its existing socket. `control_types` messages go to the device; the device's
control messages and its screen frames (`BinaryFrame` kind 3) come back (the device side is `Link.handler`).

Local only: a request with an `Origin` header (a browser page) or Cloudflare's `Cf-Connecting-Ip` / `Cf-Ray` (it came
through the tunnel) gets no socket (`refused`). The controller proves itself with header `X-Clark-Key` = keyring
`clark.core` `control.key`, read per connection. Close codes: 4003 a wrong or missing key, 4404 `offline` (the device
is not connected, or dropped: an open session is first told `ControlEnded(error)`), 4409 the device already has a
controller, 4400 a message that is not a control message. A controller that leaves ends the device's session at once
(`ControlEnd(controller_gone)`). While the emergency stop is on (or unknown) a `Look` is answered `Looked(stopped)` and
a `ControlStart` is answered `ControlEnded(stopped)` here and never reaches the device; `Link.stop_control` ends the
open ones."""

import contextlib
import logging
import uuid
from uuid import UUID

from pydantic import ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from clark.common.config import control_key_ok
from clark.protocol import contracts
from clark.protocol.contracts import ControlEnd, ControlEnded, ControlStart, Look, Looked

log = logging.getLogger("clark.device_link")

PREFIX = "/control/"
REFUSED, BROKEN, OFFLINE, BUSY = 4003, 4400, 4404, 4409
NOT_LOCAL = ("Origin", "Cf-Connecting-Ip", "Cf-Ray")


def refused(request) -> bool:
    """True for a browser page or a request that came through the tunnel."""
    return any(name in request.headers for name in NOT_LOCAL)


class Controller:
    """An open `/control` socket, bound to the device connection it drives."""

    def __init__(self, ws: ServerConnection, device: ServerConnection):
        self.ws, self.device = ws, device
        self.session: UUID | None = None  # the open session: the last ControlStart forwarded

    async def end_device(self, reason: str) -> None:
        """`ControlEnd(reason)` to the device for the open session, if any."""
        session, self.session = self.session, None
        if session is not None:
            with contextlib.suppress(ConnectionClosed):
                await self.device.send(ControlEnd(session=session, reason=reason).model_dump_json())

    async def device_gone(self) -> None:
        """The device dropped: `ControlEnded(error)` for an open session, then 4404."""
        session, self.session = self.session, None
        try:
            if session is not None:
                await self.ws.send(ControlEnded(session=session, reason="error").model_dump_json())
            await self.ws.close(OFFLINE, "offline")
        except ConnectionClosed:
            pass


async def serve(link, ws: ServerConnection, raw_id: str) -> None:
    """One controller connection, for its whole life. `link` is the `server.Link`."""
    assert ws.request is not None  # the handshake is done
    if not control_key_ok(ws.request.headers):
        await ws.close(REFUSED, "wrong or missing X-Clark-Key")
        return
    try:
        device_id = str(uuid.UUID(raw_id))
    except ValueError:
        device_id = None
    device = link.sockets.get(device_id)
    if device is None:
        await ws.close(OFFLINE, "offline")
        return
    if device_id in link.controllers:
        await ws.close(BUSY, "the device already has a controller")
        return
    ws.protocol.max_size = None  # an authenticated socket has no size cap (D-Z)
    c = link.controllers[device_id] = Controller(ws, device)
    try:
        async for raw in ws:
            try:
                message = contracts.from_link.validate_json(raw)
            except ValidationError:
                message = None
            if message is None or message.type not in contracts.control_types:
                await ws.close(BROKEN, "not a control message")
                return
            if isinstance(message, ControlStart):
                if link.stopped.is_set():
                    await ws.send(ControlEnded(session=message.session, reason="stopped").model_dump_json())
                    continue
                c.session = message.session
            elif isinstance(message, Look) and link.stopped.is_set():  # a look is refused too; the device is not asked
                await ws.send(Looked.refused(message.seq, "stopped").model_dump_json())
                continue
            elif isinstance(message, ControlEnd):
                c.session = None
            try:
                await device.send(raw)
            except ConnectionClosed:
                await c.device_gone()
                return
    except ConnectionClosed:
        pass
    finally:
        if link.controllers.get(device_id) is c:
            del link.controllers[device_id]
        await c.end_device("controller_gone")
