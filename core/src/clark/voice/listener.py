"""The listener's connections: `/device/<device_id>` from `device-link` (one per device: JSON voice
messages and binary `BinaryFrame`s), `/core` from `agent:core`, `/alive` for the self-probe. The first two are let in
only with header `X-Clark-Key` = keyring `clark.core` `control.key`, checked at the handshake. What the messages do is
`Voice`'s."""

import asyncio
import logging
import uuid
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from clark.common.config import control_key_ok
from clark.protocol import contracts
from clark.protocol.voice_link import from_core

if TYPE_CHECKING:
    from clark.voice.server import Voice

log = logging.getLogger(__name__)

UNKNOWN_DEVICE = 4403  # close code for a `/device/<id>` with no `devices` row
# Microphone frames waiting for local STT per device connection (5 s at 20 ms): past it the receive loop waits, so the
# relay and the socket hold back the device as before; no frame is dropped mid-utterance.
MIC_BACKLOG_FRAMES = 250


def listen(voice: "Voice", host: str, port: int):
    """The listener (an async context manager). `origins=[None]` refuses every handshake with an `Origin` header:
    browsers always send one, `agent:core` and `device-link` never do (D-CW)."""

    async def handler(ws: ServerConnection) -> None:
        assert ws.request is not None, "the handshake is done"
        device_id = _device_id(urlsplit(ws.request.path).path)
        if device_id is None:
            await _core(voice, ws)
        elif await voice.db.select("devices", id=device_id):
            await _device(voice, device_id, ws)
        else:
            await ws.close(UNKNOWN_DEVICE, "unknown device")  # D-CW: only a signed-in device's relay gets tokens

    return ws_serve(handler, host, port, process_request=_let_in, max_size=None, origins=[None])


def _device_id(path: str) -> str | None:
    prefix, _, rest = path.partition("/device/")
    if prefix:
        return None
    try:
        return str(uuid.UUID(rest))
    except ValueError:
        return None


def _let_in(connection: ServerConnection, request):
    path = urlsplit(request.path).path
    if path == "/alive":
        return connection.respond(HTTPStatus.OK, "alive\n")
    if path != "/core" and not _device_id(path):
        return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
    if not control_key_ok(request.headers):  # else any local program could take Core's place
        return connection.respond(HTTPStatus.UNAUTHORIZED, "wrong or missing X-Clark-Key\n")
    return None


async def _core(voice: "Voice", ws: ServerConnection) -> None:
    try:
        await voice.core_connected(ws)
        async for raw in ws:
            try:
                await voice.from_core(from_core.validate_json(raw))
            except Exception:  # one bad message or a database error: logged, the link goes on
                log.exception("voice: a message from core failed")
    except ConnectionClosed:
        pass
    finally:
        await voice.core_gone(ws)


async def _device(voice: "Voice", device_id: str, ws: ServerConnection) -> None:
    mic: asyncio.Queue[bytes] = asyncio.Queue(MIC_BACKLOG_FRAMES)  # this device's microphone frames, for `_hear`
    hearing = asyncio.create_task(_hear(voice, device_id, mic))
    try:
        await voice.device_connected(device_id, ws)
        async for raw in ws:
            try:
                if isinstance(raw, bytes):
                    await mic.put(raw)
                else:
                    await voice.from_device(device_id, contracts.from_device.validate_json(raw))
            except Exception:  # one bad message or a database error: logged, the link goes on
                log.exception("voice: a message from device %s failed", device_id)
    except ConnectionClosed:
        pass
    finally:
        hearing.cancel()
        await voice.device_gone(device_id, ws)


async def _hear(voice: "Voice", device_id: str, mic: asyncio.Queue[bytes]) -> None:
    """One device connection's frames to local STT, in order, apart from its receive loop: a decode in progress never
    holds the device's other messages (a `Heard`, a `CutIn`)."""
    while True:
        frame = await mic.get()
        try:
            await voice.device_audio(device_id, frame)
        except Exception:  # one bad frame or a model error: logged, the next frame goes on
            log.exception("voice: a frame from device %s failed", device_id)
