"""The connections `voice` holds now, one per device (its relay) and Core's, and sending on them. A message to one that
is not connected is dropped: what it missed is told again when it connects."""

import contextlib
import logging

from pydantic import BaseModel
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

log = logging.getLogger(__name__)


class Links:
    def __init__(self, db):
        self.db = db
        self.devices: dict[str, ServerConnection] = {}  # device id -> its relay connection
        self.core: ServerConnection | None = None

    async def _send(self, ws, message: BaseModel | bytes) -> None:
        if ws is None:
            return
        with contextlib.suppress(ConnectionClosed):  # its handler cleans up
            await ws.send(message if isinstance(message, bytes) else message.model_dump_json())

    async def to_device(self, device_id: str, message: BaseModel | bytes) -> None:
        await self._send(self.devices.get(device_id), message)

    async def to_core(self, message: BaseModel) -> None:
        await self._send(self.core, message)

    async def name(self, device_id: str) -> str | None:
        """The device's name; None also when the read fails: a name must not decide whether a device is told of its
        talk."""
        try:
            rows = await self.db.select("devices", id=device_id)
        except Exception:
            log.exception("the name of device %s not read", device_id)
            return None
        return rows[0]["name"] if rows else None
