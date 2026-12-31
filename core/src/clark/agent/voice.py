"""Core's side of the link to the `voice` process: Clark's [Conversation] spans and turn
state go out; the owner's spoken messages, stops, cuts and the conversation state come back.

`voice` may be down or restarting at any time: Core never waits for it. `send` drops a message while disconnected
(the message rows are the record), and `run` connects again with a backoff, without a count limit (D-Z).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import BaseModel, ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from clark.common.config import control_key
from clark.protocol.voice_link import (
    RECONNECT_FIRST_SECONDS,
    RECONNECT_MAX_SECONDS,
    VoiceCall,
    VoiceCut,
    VoiceOwner,
    VoicePause,
    VoiceState,
    VoiceStop,
    to_core,
)

log = logging.getLogger(__name__)

CLOSED = VoiceState(open=False, device_name=None)


class VoiceLink:
    """`on_owner()`, `on_stop()`, `on_call()` (the owner answered a call) and `on_cut(message_id, heard)` are awaited in
    the order the messages arrive; `on_pause()` (the owner's pause started) is called with no arguments;
    `on_state(state)` is called with each new state (closed when the link drops). One that raises is logged and the link
    goes on."""

    def __init__(
        self,
        on_owner: Callable[[], Awaitable[None]],
        on_stop: Callable[[], Awaitable[None]],
        on_cut: Callable[[UUID, int], Awaitable[None]],
        on_state: Callable[[VoiceState], None],
        on_call: Callable[[], Awaitable[None]],
        on_pause: Callable[[], None],
    ):
        self.on_owner, self.on_stop, self.on_cut, self.on_state = on_owner, on_stop, on_cut, on_state
        self.on_call, self.on_pause = on_call, on_pause
        self.state = CLOSED  # the last voice_state received; closed while `voice` is not connected
        self._out: asyncio.Queue[BaseModel] | None = None  # set while connected
        self._problem: str | None = None
        self.generation = 0  # bumped on each connect: a span whose start went out on an older link lost its start

    def send(self, message: BaseModel) -> bool:
        """Queues `message` while connected; False when it is dropped. True means queued: a piece still queued when
        the link drops is lost, which the caller sees as a changed `generation`."""
        if self._out is None:
            return False
        self._out.put_nowait(message)
        return True

    async def run(self, url: str) -> None:
        delay = RECONNECT_FIRST_SECONDS
        while True:
            generation = self.generation
            try:
                await self._connection(url)
            except Exception as e:  # down, dropped, a contract violation, or anything else: Core goes on without it
                problem = type(e).__name__ if isinstance(e, ValidationError) else repr(e)
                if problem != self._problem:  # once per run of the same failure: `voice` may be down for hours
                    expected = isinstance(e, (OSError, WebSocketException, ValueError))
                    log.log(
                        logging.WARNING if expected else logging.ERROR,
                        "voice link: %s; retrying, at most every %s s",
                        problem,
                        RECONNECT_MAX_SECONDS,
                        exc_info=not expected,
                    )
                    self._problem = problem
            finally:
                self._out = None
                self._set_state(CLOSED)
            if self.generation != generation:  # it was connected: the backoff starts over
                delay = RECONNECT_FIRST_SECONDS
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_SECONDS)

    def _set_state(self, state: VoiceState) -> None:
        if state == self.state:  # a failed reconnect every second resets an already closed state: no news
            return
        self.state = state
        try:
            self.on_state(state)
        except Exception:
            log.exception("voice state not taken")

    async def _connection(self, url: str) -> None:
        # No size cap (D-Z); no system proxy, which would see the key.
        async with connect(
            url, max_size=None, proxy=None, additional_headers={"X-Clark-Key": control_key() or ""}
        ) as ws:
            if self._problem is not None:
                log.info("voice link connected again")
            self._problem = None
            self.generation += 1
            self._out = asyncio.Queue()
            sender = asyncio.create_task(self._sender(ws, self._out))
            try:
                async for raw in ws:
                    await self._take(to_core.validate_json(raw))
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)

    async def _sender(self, ws, out: asyncio.Queue) -> None:
        while True:
            await ws.send((await out.get()).model_dump_json())

    async def _take(self, message: BaseModel) -> None:
        if isinstance(message, VoiceState):
            self._set_state(message)
            return
        try:
            if isinstance(message, VoiceOwner):
                await self.on_owner()
            elif isinstance(message, VoiceStop):
                await self.on_stop()
            elif isinstance(message, VoiceCut):
                await self.on_cut(message.message_id, message.heard)
            elif isinstance(message, VoiceCall):
                await self.on_call()
            elif isinstance(message, VoicePause):
                self.on_pause()
        except Exception:
            log.exception("voice message %s failed", type(message).__name__)
