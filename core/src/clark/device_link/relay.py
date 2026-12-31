"""One device's link to `voice` (D-BG): a client WebSocket to `voice`'s `/device/<device_id>`,
held while the device is connected and opened again after a drop, backing off from `RECONNECT_FIRST_SECONDS` to
`RECONNECT_MAX_SECONDS`. The device's voice
messages and audio frames go up unchanged, everything from `voice` comes down unchanged. A drop ends the device's open
conversation with a `TalkEnd`; `voice` sees the same drop as the device leaving."""

import asyncio
import json
import logging
import time
from uuid import UUID

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from clark.common.config import control_key
from clark.protocol.contracts import TalkEnd
from clark.protocol.voice_link import (
    MAX_RELAY_DELAY_SECONDS,
    RECONNECT_FIRST_SECONDS,
    RECONNECT_MAX_SECONDS,
)

log = logging.getLogger("clark.device_link")


class _DeviceGone(Exception):
    pass


class Relay:
    def __init__(self, device_id: str, url: str):
        self.device_id = device_id
        self.url = f"{url}/device/{device_id}"
        # The last TalkStart (or TalkMoved: the watch shows a talk heard elsewhere) relayed, until `voice`'s TalkEnd for
        # it (which it also sends after the device's own TalkEnded, so that one clears it too).
        self.conversation_id: str | None = None
        self._out: asyncio.Queue | None = None  # device -> voice while connected; uncapped (D-Z)
        self._problem: str | None = None
        self._wait = RECONNECT_FIRST_SECONDS  # the next reconnect's wait

    def send(self, data: str | bytes) -> None:
        """Queues a device message for `voice` without waiting on it: a slow `voice` never holds up the device's
        other messages. Dropped while `voice` is not connected: after a drop the device's conversation is over, and
        before the first connection opens there is none yet (`voice` sends the device its tokens on connect)."""
        if self._out is not None:
            self._out.put_nowait((time.monotonic(), data))

    async def run(self, device) -> None:
        """Until cancelled (the device left). A device send that fails ends it: the device is gone."""
        while True:
            try:
                await self._connection(device)
            except _DeviceGone:
                return
            except (OSError, WebSocketException) as e:  # `voice` down or dropped (ConnectionClosed included)
                if repr(e) != self._problem:  # once per run of the same failure: `voice` may be down for long
                    log.warning("device %s: voice relay: %r; retrying with backoff", self.device_id, e)
                    self._problem = repr(e)
            except Exception:  # anything else is a bug: logged, and the relay goes on
                log.exception("device %s: voice relay failed; retrying with backoff", self.device_id)
            finally:
                self._out = None
            if self.conversation_id is not None:
                end = TalkEnd(conversation_id=UUID(self.conversation_id))
                self.conversation_id = None
                try:
                    await device.send(end.model_dump_json())
                except ConnectionClosed:
                    return
            await asyncio.sleep(self._wait)
            self._wait = min(self._wait * 2, RECONNECT_MAX_SECONDS)

    async def _connection(self, device) -> None:
        # No size cap (D-Z); no system proxy, which would see the key.
        async with connect(
            self.url, max_size=None, proxy=None, additional_headers={"X-Clark-Key": control_key() or ""}
        ) as voice:
            self._problem, self._wait = None, RECONNECT_FIRST_SECONDS
            self._out = out = asyncio.Queue()
            sender = asyncio.create_task(self._sender(voice, out))
            receiver = asyncio.create_task(self._receiver(voice, device))
            try:
                done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # a failed sender ends the receiver and this connection too
            finally:
                self._out = None  # no more frames can enter this generation
                for task in (sender, receiver):
                    task.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
                if not out.empty():
                    log.info("device %s: ended voice link with %s unsent frames", self.device_id, out.qsize())

    async def _receiver(self, voice, device) -> None:
        async for data in voice:
            if isinstance(data, str):
                self._track(data)
            try:
                await device.send(data)
            except ConnectionClosed:
                raise _DeviceGone from None

    @staticmethod
    async def _sender(voice, out: asyncio.Queue) -> None:
        while True:
            queued, data = await out.get()
            remaining = MAX_RELAY_DELAY_SECONDS - (time.monotonic() - queued)
            if remaining <= 0:
                raise TimeoutError("voice relay backlog exceeded live-audio deadline")
            await asyncio.wait_for(voice.send(data), remaining)

    def _track(self, text: str) -> None:
        try:
            message = json.loads(text)
        except ValueError:
            return  # relayed as it is; `voice` keeps to the contract
        if message.get("type") in ("talk_start", "talk_moved"):
            self.conversation_id = message["conversation_id"]
        elif message.get("type") == "talk_end" and message.get("conversation_id") == self.conversation_id:
            self.conversation_id = None
