"""One WebSocket per device: the owner's hosted session, the notification state, device state and taps.

Devices reach this listener through the Cloudflare tunnel at /devices; the Main Computer's own app over 127.0.0.1.
Every message is checked against `protocol.contracts`; voice messages and binary audio frames go on to `voice` through
the device's `relay.Relay`. Close codes: 4001 the token expired without an `auth` renewal,
4003 refused (not the owner, `aal1`, an OAuth client's token (`oauth_client`), a bad token, no owner set, the device
was removed), 4400 a message that breaks the contract, 4426 an app whose `protocol` is not the contract's. A 4003 whose
reason is in `contracts.SIGNED_OUT` (removed, not the owner) ends the device's session: the apps forget it and wait for
a new sign-in instead of reconnecting.

`/ask/<device id>` (local only, `ask.py`) sends one request to a connected phone and waits for its answer.

`/control/<device id>` (local controllers only, `control.py`) drives one connected device through its socket: the
device's control messages and screen frames (`BinaryFrame` kind 3) go to that controller, never to `voice`.
"""

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import time
from http import HTTPStatus
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from clark.common import hosted
from clark.common.text import PACKAGE, fenced, printable
from clark.common.websocket_logging import quiet_alive
from clark.device_link import ask, control, health
from clark.device_link.device_state import DeviceState
from clark.device_link.relay import Relay
from clark.kernel import owner, proc, voice_gate
from clark.kernel.audit import audit
from clark.kernel.db import storable
from clark.kernel.live import follow_estop, watch
from clark.kernel.owner import REMOVED, Refused
from clark.protocol import contracts
from clark.protocol.contracts import (
    EXPIRED,
    REFUSED,
    Ack,
    Auth,
    BinaryFrame,
    Bye,
    ControlEnded,
    ControlReady,
    Fcm,
    Hello,
    NotificationsShown,
    Notify,
    NotifyState,
    PhoneNotification,
    State,
    Welcome,
)
from clark.protocol.device_endpoints import PORT
from clark.protocol.voice_link import VOICE_PORT

log = logging.getLogger("clark.device_link")

HOST = "127.0.0.1"
VOICE_URL = f"ws://{HOST}:{VOICE_PORT}"  # the installed `voice`; tests replace it (tests/conftest.py)
HELLO_SECONDS = 10  # security bound on unauthenticated sockets: the hello must come within this
BROKEN = 4400
# a write the database did not answer: tried again after the first, doubling to the second
WRITE_RETRY_SECONDS = (
    1,
    30,
)


@functools.cache
def _verifier(url: str) -> hosted.Verifier:
    return hosted.Verifier(url)  # one per project url: its PyJWKClient caches the key set


class Link:
    def __init__(self, db, verifier=_verifier, voice_url: str | None = None):
        self.db = db
        self.verifier = verifier
        # `voice`'s listener; each device's relay connects to its `/device/<id>`
        self.voice_url = voice_url or VOICE_URL
        # One relay per device id, its newest connection's: two would knock each other off `voice` (which keeps one
        # socket per device) while an older connection waits for its ping timeout.
        self.relays: dict[str, asyncio.Task] = {}
        self.devices: dict[ServerConnection, dict] = {}  # an authenticated connection -> its device row
        self.welcomed: set[ServerConnection] = set()  # connections that got Welcome: the notify broadcast's targets
        self.sockets: dict[str, ServerConnection] = {}  # a device id -> its newest connection, for `/control`
        self.controllers: dict[str, control.Controller] = {}  # a device id -> its `/control` socket
        self.asks: dict[UUID, tuple[ServerConnection, str]] = {}  # a request id -> its `/ask` socket, the device asked
        self.stopped = asyncio.Event()  # the emergency stop; unknown (on) until the first read (`follow_estop`)
        self.stopped.set()
        self.sent: dict[ServerConnection, int] = {}  # the last state version each connection was sent
        self.queues: dict[ServerConnection, str] = {}
        self.last_seq: dict[ServerConnection, int] = {}  # the last queued message each connection's device had handled
        self.claimed: set[str] = set()  # old rows a hello is taking over (`_takeover`), until its connection ends
        self.state = DeviceState(db, lambda device_id: any(d["id"] == device_id for d in self.devices.values()))
        self.leaving: set[asyncio.Task] = set()  # the writes of `disconnected_at` on their way (`_left`)
        self.port: int | None = None
        self.listening = asyncio.Event()

    async def auth(self) -> dict:
        return await self.db.setting("devices.auth")

    def process_request(self, connection: ServerConnection, request):
        path = urlsplit(request.path).path
        if path == "/alive":
            return connection.respond(HTTPStatus.OK, "alive\n")
        if path.startswith((control.PREFIX, ask.PREFIX)):
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden\n") if control.refused(request) else None
        if path != "/devices":
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
        return None

    async def _owner(self, token: str) -> dict:
        """The token's claims when it is a live aal2 token of the owner; Refused otherwise."""
        return await owner.claims(await self.auth(), self.verifier, token)

    async def _takeover(self, device_id: str, platform: str, hardware_hash: str) -> str | None:
        """The id of the oldest row of this hardware (same platform) when the hello's id has no row: a reinstalled
        app keeps its device row. Never a row connected on another socket now (two installs at once). A removed
        device has no row left, so it is never taken over."""
        if await self.db.select("devices", id=device_id):
            return None
        rows = await self.db.select("devices", order="created_at", platform=platform, hardware_hash=hardware_hash)
        # No await from here to the claim: two hellos racing for one old row cannot both get it. The claim is held
        # until the connection ends (`handler`'s finally); `self.devices` covers it once the row is connected.
        online = {d["id"] for d in self.devices.values()} | self.claimed
        taken = next((r["id"] for r in rows if r["id"] not in online), None)
        if taken is not None:
            self.claimed.add(taken)
        return taken

    async def _hello(self, ws: ServerConnection) -> Hello:
        """The connection's first message."""
        try:  # bounds only an unauthenticated socket on the public tunnel, never the owner's work
            first = await asyncio.wait_for(ws.recv(), HELLO_SECONDS)
        except TimeoutError:
            raise Refused(REFUSED, "no hello") from None
        # An app of another protocol cannot be checked against this one's hello (it lacks fields): its number is
        # read first, so it is told to update instead of "broken".
        try:
            raw = json.loads(first)
        except ValueError:
            raw = None
        if isinstance(raw, dict) and raw.get("type") == "hello" and raw.get("protocol") != contracts.PROTOCOL:
            raise Refused(contracts.OUTDATED, contracts.outdated_reason(raw.get("protocol"), contracts.PROTOCOL))
        hello = self._parse(first)
        if not isinstance(hello, Hello):
            raise Refused(BROKEN, "the first message must be hello")
        return hello

    async def handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None  # the handshake is done
        path = urlsplit(ws.request.path).path
        if path.startswith(control.PREFIX):
            return await control.serve(self, ws, path.removeprefix(control.PREFIX))
        if path.startswith(ask.PREFIX):
            return await ask.serve(self, ws, path.removeprefix(ask.PREFIX))
        device_id = ""  # until the hello names it
        relaying = None
        todo: asyncio.Queue = asyncio.Queue()  # what this device reported, in order, for `_write_all`
        writing = None
        try:
            hello = await self._hello(ws)
            claims = await self._owner(hello.token)
            device_id = str(hello.device_id)
            await owner.tombstone(self.db, device_id, claims)
            hardware_hash = None  # only the hash is kept: the raw id never reaches a row or a log
            if hello.hardware_id is not None:
                hardware_hash = hashlib.sha256(f"{hello.platform}:{hello.hardware_id}".encode()).hexdigest()
                if taken := await self._takeover(device_id, hello.platform, hardware_hash):
                    device_id = taken
            exp = claims["exp"]
            ws.protocol.max_size = None  # the owner's messages have no size cap (D-Z); read per frame by websockets
            row = {
                "id": device_id,
                "name": hello.name,
                "platform": hello.platform,
                "connected_at": "now",
                "disconnected_at": None,
            }
            row["capabilities"] = list(hello.capabilities)
            if (
                hello.platform == "wear"
            ):  # unknown until its sensor speaks: the state after the welcome leaves it out till then
                row["worn"] = None
            if hardware_hash is not None:
                row["hardware_hash"] = hardware_hash
            self.devices[ws] = await self.db.upsert("devices", row)
            await self.state.joined(self.devices[ws])
            self.last_seq[ws] = await self._queue(device_id, hello.queue)
            self.queues[ws] = str(hello.queue)
            if device_id != str(hello.device_id):  # a reinstall: the old row, with its triggers and permissions
                await audit(self.db, "device.takeover", device_id, {"from": str(hello.device_id)})
            await self._send(ws, Welcome(device_id=UUID(device_id)))
            self.welcomed.add(ws)  # a notify broadcast reaches the socket only now: Welcome is always the first message
            relay = Relay(device_id, self.voice_url)
            older = self.relays.get(device_id)
            relaying = self.relays[device_id] = asyncio.create_task(relay.run(ws))
            self.sockets[device_id] = ws
            if (c := self.controllers.get(device_id)) is not None and c.device is not ws:
                # it drives the connection this one replaces, which may take its ping timeout to end
                await c.device_gone()
            if older is not None:  # cancelled before it can run again: no TalkEnd from it, no reconnect
                await self._stop(older)
            await self._notify(ws, await self._state())
            writing = asyncio.create_task(self._write_all(ws, device_id, todo))
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), max(0.0, exp - time.time()))
                except TimeoutError:
                    raise Refused(EXPIRED, "expired") from None
                if isinstance(raw, bytes):  # a `BinaryFrame`: a screenshot to the controller, never to `voice`
                    if raw[:1] == bytes([BinaryFrame.SCREEN]):
                        await self._to_controller(device_id, ws, raw)
                    else:  # `voice` reads the rest
                        relay.send(raw)
                    continue
                message = self._parse(raw)
                if message.type in contracts.voice_types:
                    relay.send(raw)
                elif message.type in contracts.control_types:
                    await self._to_controller(device_id, ws, raw, message)
                elif isinstance(message, Auth):
                    exp = (await self._owner(message.token))["exp"]
                elif isinstance(message, State | Fcm) or message.type in contracts.queued_types:
                    todo.put_nowait(message)  # apart from this loop, which also relays the microphone
                else:  # hello again
                    raise Refused(BROKEN, f"unexpected {message.type}")
        except Refused as e:
            await self._bye(ws, device_id, e)
        except ConnectionClosed:
            pass
        finally:
            if self.sockets.get(device_id) is ws:
                del self.sockets[device_id]
            if (c := self.controllers.get(device_id)) is not None and c.device is ws:
                await c.device_gone()
            if relaying is not None:  # its `voice` connection closes with it: `voice` sees the device leave
                if self.relays.get(device_id) is relaying:
                    del self.relays[device_id]
                await self._stop(relaying)
            if writing is not None:  # what came before the end is still written, as long as the database answers
                await ws.close(1011)  # after an unexpected error it is still open, with nobody reading it
                todo.put_nowait(None)
                await asyncio.gather(writing, return_exceptions=True)
            self.sent.pop(ws, None)
            self.last_seq.pop(ws, None)
            self.queues.pop(ws, None)
            # A newer connection of the same device (a reconnect before this one's ping timeout) stays connected.
            self.welcomed.discard(ws)
            popped = self.devices.pop(ws, None) is not None  # not when follow_devices already dropped a removed device
            last = all(d["id"] != device_id for d in self.devices.values())
            if last:
                self.state.left(device_id)
            if popped and last:
                task = asyncio.create_task(self._left(device_id))  # apart: a closing server waits for its handlers
                self.leaving.add(task)
                task.add_done_callback(self.leaving.discard)
            self.claimed.discard(device_id)  # a taken-over row can be taken again

    async def _left(self, device_id: str) -> None:
        """Writes that the device is gone. While the database does not answer it is tried again, until the device is
        back: else the row says connected, and the voice gate counts it, until the next hello."""
        delay, longest = WRITE_RETRY_SECONDS
        while all(d["id"] != device_id for d in self.devices.values()):
            try:
                await self.db.update("devices", {"disconnected_at": "now"}, id=device_id)
                return
            except (OSError, httpx.TransportError):
                log.warning("device %s: disconnected_at not written", device_id)
            except Exception:
                log.exception("device %s: disconnected_at not written", device_id)
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, longest)

    async def _bye(self, ws: ServerConnection, device_id: str, e: Refused) -> None:
        log.info("device %s: closed %s (%s)", device_id, e.code, e.reason)
        try:
            await self._send(ws, Bye(reason=e.reason))
            await ws.close(e.code, e.reason)
        except ConnectionClosed:
            pass

    async def _write_all(self, ws: ServerConnection, device_id: str, todo: asyncio.Queue) -> None:
        """One connection's writes, in order, until None. A database that does not answer is tried again while the
        connection is open (nothing was acknowledged); any other failure ends the connection, and the device sends
        its queue again."""
        try:
            while (message := await todo.get()) is not None:
                delay, longest = WRITE_RETRY_SECONDS
                while True:
                    try:
                        await self._write(ws, device_id, message)
                        break
                    except (OSError, httpx.TransportError):
                        log.warning("device %s: %s not written", device_id, message.type)
                        try:
                            await asyncio.wait_for(ws.wait_closed(), delay)
                            return
                        except TimeoutError:  # still open
                            delay = min(delay * 2, longest)
        except Refused as e:
            await self._bye(ws, device_id, e)
        except ConnectionClosed:
            pass
        except Exception:
            log.exception("device %s: a write failed", device_id)
            await ws.close(1011, "write failed")

    async def _write(self, ws: ServerConnection, device_id: str, message) -> None:
        if isinstance(message, State):
            if self.sockets.get(device_id, ws) is not ws:
                return  # a newer connection sent the full state: this one's is older (a push token is sent only once)
            # Gone from `devices`: follow_devices dropped it, its close is on the way. No row: removed just now.
            if ws not in self.devices or not await self.state.changed(device_id, message):
                raise Refused(REFUSED, REMOVED)
        elif isinstance(message, Fcm):
            await self.db.update("devices", {"fcm_token": message.token}, id=device_id)
        else:
            await self._queued(ws, device_id, message)

    async def _queue(self, device_id: str, queue) -> int:
        """The device's queue position: kept while it sends the same queue, restarted at 0 for a new one (the app
        lost its outbox, so its numbering began again)."""
        rows = await self.db.select("device_queues", device_id=device_id)
        if rows and rows[0]["queue_id"] == str(queue):
            return rows[0]["last_seq"]
        await self.db.upsert("device_queues", {"device_id": device_id, "queue_id": str(queue), "last_seq": 0})
        return 0

    async def _queued(self, ws: ServerConnection, device_id: str, message) -> None:
        """Commit database effects, a durable receipt and the queue cursor before acknowledging."""
        if message.seq > self.last_seq[ws]:
            payload = message.model_dump(mode="json")
            body = None
            if isinstance(message, PhoneNotification):
                for key in ("key", "package", "app", "title", "text"):
                    payload[key] = storable(payload[key])
                shown = payload["package"] if PACKAGE.fullmatch(payload["package"]) else "an app"
                body = f"Phone notification from {shown}\n" + fenced(
                    "a phone notification",
                    f"app: {printable(message.app, newlines=False)}\ntitle: {printable(message.title, newlines=False)}\n{printable(message.text)}",
                )
            if isinstance(message, NotificationsShown):
                payload["keys"] = [storable(key) for key in payload["keys"]]
            if message.type in ("notification_result", "location", "file_result", "health_result"):
                # A live /ask response has no database effect. A dropped requester cannot be resumed.
                await ask.answered(self, message, device_id)
            if message.type == "file_result":
                payload.pop("data")  # file contents never reach a row (D-EU)
            if message.type == "health_result":
                payload = {"type": message.type, "seq": message.seq}  # the value goes to the asker only
            if message.type == "health":
                for sample in payload["samples"]:
                    sample["id"] = storable(sample["id"])
                payload["removed"] = [storable(id_) for id_ in payload["removed"]]
            result = await self.db.rpc(
                "device_accept", p_device=device_id, p_queue=self.queues[ws], p_message=payload, p_body=body
            )
            if result.get("outcome") == "rejected":
                log.info("device %s: %s durably rejected (%s)", device_id, message.type, result["code"])
            self.last_seq[ws] = message.seq
        if message.type == "health":  # also for one stored before: a crash or a failed try may have come before this
            await health.fire(self.db, {s.kind for s in message.samples})
        # Closed meanwhile: the device sends it again. What it reported after this is still written.
        with contextlib.suppress(ConnectionClosed):
            await self._send(ws, Ack(seq=message.seq))

    async def _to_controller(self, device_id: str, ws: ServerConnection, raw: str | bytes, message=None) -> None:
        """A control message (`message`, parsed) or screen frame to this connection's controller; dropped when there
        is none. A session the device ended (ControlEnded, or a ControlReady that did not start it) is no longer open:
        no ControlEnded(error) on a later drop, no ControlEnd for it on the stop or the controller leaving."""
        if (c := self.controllers.get(device_id)) is not None and c.device is ws:
            if isinstance(message, ControlEnded) or (isinstance(message, ControlReady) and message.outcome != "ok"):
                c.session = None
            with contextlib.suppress(ConnectionClosed):  # the controller left; its handler ends the session
                await c.ws.send(raw)

    async def stop_control(self) -> None:
        """The emergency stop is on: every device in control is told to stop at once."""
        for c in list(self.controllers.values()):
            await c.end_device("stopped")

    @staticmethod
    async def _stop(relaying: asyncio.Task) -> None:
        relaying.cancel()
        (result,) = await asyncio.gather(relaying, return_exceptions=True)
        if isinstance(result, Exception):  # not the cancel (a BaseException): the relay ended on its own
            log.error("voice relay ended", exc_info=result)

    @staticmethod
    def _parse(raw):
        try:
            return contracts.from_device.validate_json(raw)
        except ValidationError as e:
            error = e.errors()[0]
            where = ".".join(str(part) for part in error["loc"])
            raise Refused(BROKEN, f"{where}: {error['msg']}"[:120]) from None  # a close reason is at most 123 bytes

    async def _send(self, ws: ServerConnection, message) -> None:
        await ws.send(message.model_dump_json())

    async def _state(self) -> dict:
        return (await self.db.select("notify_state", id=1))[0]["state"]

    async def _notify(self, ws: ServerConnection, state: dict) -> None:
        """Sends the state when it is newer than what this connection has; nothing before the notifier's first
        write. The notifier's `version` only grows: a late, older read (the join snapshot racing a broadcast) is
        dropped instead of replacing the newer state on the device."""
        if not state or state["version"] <= self.sent.get(ws, -1):
            return
        try:
            notify = Notify(state=NotifyState.model_validate(state))
        except ValidationError:  # a row an older notifier wrote: the notifier's next pass replaces it
            log.warning("notify_state does not match the contract yet; not sent")
            return
        self.sent[ws] = state["version"]  # before the await: a concurrent older send sees it
        await self._send(ws, notify)

    async def follow_notify(self) -> None:
        async for _ in watch(self.db, "notify_state", None):
            try:
                state = await self._state()
                for ws in [w for w in self.devices if w in self.welcomed]:
                    with contextlib.suppress(ConnectionClosed):  # its handler cleans up
                        await self._notify(ws, state)
            except Exception:  # DB down: the next wake (at least the safety read) tries again
                log.exception("notify broadcast failed")

    async def follow_devices(self) -> None:
        """A device removed meanwhile (Devices, Remove) is closed with 4003."""
        async for _ in watch(self.db, "devices", None):
            try:
                judged = dict(self.devices)  # a device that joins during the read is not in its answer
                ids = {d["id"] for d in await self.db.select("devices", in_={"id": [d["id"] for d in judged.values()]})}
                for ws, device in judged.items():
                    # Popped: no disconnected_at for a row that is gone. Not there: its connection ended meanwhile.
                    if device["id"] not in ids and self.devices.pop(ws, None) is not None:
                        try:
                            await self._send(ws, Bye(reason=REMOVED))
                            await ws.close(REFUSED, REMOVED)
                        except ConnectionClosed:
                            pass
            except Exception:  # DB down: the next wake tries again
                log.exception("removed-device check failed")


async def reset_connections(db) -> None:
    """Every device is disconnected while device-link is not running (D-V): a row left `connected` by a stop that
    wrote nothing would keep the voice gate open."""
    for d in await db.select("devices"):
        if voice_gate.connected(d):
            await db.update("devices", {"disconnected_at": "now"}, id=d["id"])


async def serve(db, host: str = HOST, port: int = PORT, *, link: Link | None = None) -> None:
    link = link or Link(db)
    await reset_connections(db)
    logging.getLogger("websockets.server").addFilter(quiet_alive)  # a filter is added once however often this runs
    # The library's default max_size until the owner's hello is verified, then none (D-Z, `handler`); keepalive
    # ping at the library default: every 20 s, closed after 20 s without a pong.
    async with ws_serve(link.handler, host, port, process_request=link.process_request) as server:
        link.port = next(iter(server.sockets)).getsockname()[1]
        link.listening.set()
        async with asyncio.TaskGroup() as tg:
            tg.create_task(link.follow_notify())
            tg.create_task(link.follow_devices())
            tg.create_task(follow_estop(db, link.stopped, link.stop_control))
            tg.create_task(proc.self_probe("device-link", [f"http://{host}:{link.port}/alive"]))
