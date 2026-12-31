"""`ui-api` (D-EZ, docs/architecture.md): one WebSocket per UI app at /ui, on one listener. A tunnel route
publishes it and the Main Computer's own app connects to it directly; nothing depends on where a connection comes
from. The owner check is device-link's (`kernel.owner`). Every table a view reads is watched from the start of the
process to its end (`Api.follow`): a `watch` message adds no Realtime binding, because the process's one channel
(`live.Hub`) is rebuilt for each new one. Close codes: 4001 expired, 4003 refused, 4400 broken contract, 4426 another
protocol."""

import asyncio
import contextlib
import functools
import json
import logging
import time
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from pydantic import ValidationError
from pydantic_core import from_json, to_json
from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from clark.common import hosted
from clark.common.websocket_logging import quiet_alive
from clark.kernel import live, owner, proc
from clark.protocol import contracts, patch, ui
from clark.ui_api import (  # noqa: F401 - each module of ops registers its ops and views
    agents,
    budgets,
    catalog,
    connections,
    devices,
    draft,
    feed,
    folders,
    home,
    memory,
    models,
    ops,
    pairing,
    seal,
    system,
    views,
    work,
)

log = logging.getLogger("clark.ui_api")
HOST = "127.0.0.1"


@functools.cache
def _verifier(url: str) -> hosted.Verifier:
    return hosted.Verifier(url)  # one per project url: its PyJWKClient caches the key set


def _parse(raw) -> ui.AppMessage:
    if isinstance(raw, bytes):
        raise owner.Refused(ui.BROKEN, "binary frames are not part of the ui contract")
    try:
        return ui.app_message.validate_json(raw)
    except ValidationError:
        raise owner.Refused(ui.BROKEN, "the message breaks the ui contract") from None


async def _send(ws: ServerConnection, message) -> None:
    await ws.send(message.model_dump_json())


async def _refuse(ws: ServerConnection, e: owner.Refused) -> None:
    log.info("ui: closed %s (%s)", e.code, e.reason)
    with contextlib.suppress(ConnectionClosed):
        await _send(ws, ui.Bye(reason=e.reason))
        await ws.close(e.code, e.reason)


class Api:
    def __init__(self, db, verifier=_verifier, seal_key=seal.public_key):
        self.db = db
        self.verifier = verifier
        self.seal_key = seal_key
        self.port: int | None = None
        self.listening = asyncio.Event()
        # Table -> the wake events of the open watches whose view reads it. The keys are every table any view reads.
        self.wakes: dict[str, set[asyncio.Event]] = {t: set() for spec in views.VIEWS.values() for t in spec.tables}
        self.sockets: dict[ServerConnection, tuple[str, dict]] = {}  # a served connection -> device id, claims
        self.changes = 0  # counts what makes a read that is under way too old to share
        self.reads: dict[
            tuple[str, str], tuple[int, asyncio.Task[dict]]
        ] = {}  # view and args -> `changes` at its start, the read

    async def auth(self) -> dict:
        return await self.db.setting("devices.auth")

    async def follow(self, table: str) -> None:
        """One watch of `table` for the life of the process: each wake reaches the open watches that read it."""
        async for _ in live.watch(self.db, table, None):
            self.changed(table)
            if table == "devices":
                await self._drop_removed()

    def changed(self, *tables: str) -> None:
        """Wakes the open watches whose view reads one of the tables."""
        self.changes += 1
        for table in tables:
            for wake in self.wakes[table]:
                wake.set()

    async def _drop_removed(self) -> None:
        """A device removed meanwhile (Devices, Remove) is closed. Its tombstone decides, never a missing row: the UI
        may be connected before its device row exists."""
        refused = []
        for ws, (device_id, claims) in list(self.sockets.items()):
            try:
                await owner.tombstone(self.db, device_id, claims)
            except owner.Refused as e:
                self.sockets.pop(ws, None)  # served nothing more from here on, even when it ignores the close
                refused.append((ws, e))
            except Exception:  # DB down: the next wake looks again
                log.exception("removed-device check failed")
        await asyncio.gather(*(_refuse(ws, e) for ws, e in refused))  # together: a silent peer holds up no other

    async def process_request(self, connection: ServerConnection, request):
        url = urlsplit(request.path)
        path = url.path
        if path == "/alive":
            return connection.respond(HTTPStatus.OK, "alive\n")
        if path in connections.CALLBACKS:  # a sign-in's redirect through the tunnel
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            status, text = await connections.callback(self.db, path, query)
            return connection.respond(HTTPStatus(status), text + "\n")
        peer = connection.remote_address  # None once the caller has gone
        if (found := pairing.answer(path, request.headers, peer[0] if peer else "")) is not None:
            status, kind, body, more = found
            response = connection.respond(status, body)
            del response.headers["Content-Type"]
            response.headers.update({"Content-Type": kind, "Cache-Control": "no-store", **more})
            return response
        if path != "/ui":
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
        return None

    async def handler(self, ws: ServerConnection) -> None:
        watches: dict[UUID, asyncio.Task] = {}
        patches = False  # the app takes `ui.Patch`
        calls: set[asyncio.Task] = set()  # a slow op never holds up the next message
        reads: set[asyncio.Task] = set()  # those of `calls` that change nothing
        try:
            try:  # bounds only an unauthenticated socket on the public tunnel, never the owner's work
                first = await asyncio.wait_for(ws.recv(), ui.HELLO_SECONDS)
            except TimeoutError:
                raise owner.Refused(ui.REFUSED, "no hello") from None
            try:  # another protocol's hello lacks fields: its number is read first, so it is told to update
                raw = json.loads(first)
            except (TypeError, ValueError):
                raw = None
            if isinstance(raw, dict) and raw.get("type") == "hello" and raw.get("protocol") != ui.UI_PROTOCOL:
                raise owner.Refused(ui.OUTDATED, contracts.outdated_reason(raw.get("protocol"), ui.UI_PROTOCOL))
            hello = _parse(first)
            if not isinstance(hello, ui.Hello):
                raise owner.Refused(ui.BROKEN, "the first message must be hello")
            claims = await owner.claims(await self.auth(), self.verifier, hello.token)
            self.sockets[ws] = (str(hello.device_id), claims)
            _, device = await asyncio.gather(
                owner.tombstone(self.db, str(hello.device_id), claims),
                self.db.select("devices", id=str(hello.device_id)),
            )
            exp = claims["exp"]
            caller = ops.Caller(str(hello.device_id), device[0]["platform"] if device else None)
            ws.protocol.max_size = None  # the owner's messages have no size cap (D-Z)
            await _send(ws, ui.Welcome(seal_key=await asyncio.to_thread(self.seal_key)))
            while True:
                try:
                    text = await asyncio.wait_for(ws.recv(), max(0.0, exp - time.time()))
                except TimeoutError:
                    raise owner.Refused(ui.EXPIRED, "expired") from None
                if ws not in self.sockets:  # removed meanwhile (`_drop_removed`)
                    raise owner.Refused(ui.REFUSED, owner.REMOVED)
                message = _parse(text)
                if isinstance(message, ui.Auth):
                    claims = await owner.claims(await self.auth(), self.verifier, message.token)
                    await owner.tombstone(self.db, str(hello.device_id), claims)
                    if ws in self.sockets:  # removed during these awaits: never put back
                        self.sockets[ws] = (str(hello.device_id), claims)
                    exp = claims["exp"]
                elif isinstance(message, ui.Call):
                    task = asyncio.create_task(self._call(ws, message, caller))
                    calls.add(task)
                    task.add_done_callback(calls.discard)
                    if (op := ops.OPS.get(message.op)) is not None and not op.wakes:
                        reads.add(task)
                        task.add_done_callback(reads.discard)
                elif isinstance(message, ui.Watch):
                    if message.request in watches:
                        raise owner.Refused(ui.BROKEN, "a watch with this request id is open")
                    watches[message.request] = asyncio.create_task(self._watch(ws, message, patches))
                elif isinstance(message, ui.Unwatch):
                    if (task := watches.pop(message.request, None)) is not None:
                        task.cancel()
                elif isinstance(message, ui.Patches):
                    patches = True
                else:  # hello again
                    raise owner.Refused(ui.BROKEN, f"unexpected {message.type}")
        except owner.Refused as e:
            await _refuse(ws, e)
        except ConnectionClosed:
            pass
        finally:
            self.sockets.pop(ws, None)
            for task in [*watches.values(), *reads]:
                task.cancel()
            # A change that began ends whole, with nobody left to answer: the handler stays for it, so the listener's
            # end (`serve`) waits for it too. The socket goes first: after an error here it would stay open meanwhile.
            await ws.close(CloseCode.INTERNAL_ERROR)
            await asyncio.gather(*watches.values(), *calls, return_exceptions=True)

    async def _call(self, ws: ServerConnection, call: ui.Call, caller: ops.Caller) -> None:
        outcome = await ops.run(self.db, call, caller)
        # Some tables a view reads are not published to Realtime (agent_groups, model_limits): a change reads again.
        # An answer that only waits (google.wait, mcp.test) changed nothing.
        if outcome.ok and ops.OPS[call.op].wakes and outcome.data != {"waiting": True}:
            self.changed(*self.wakes)
        with contextlib.suppress(ConnectionClosed):
            await _send(ws, outcome)

    async def _read(self, watch: ui.Watch) -> dict:
        """The view's data. Watches of one view woken by one change share its read (the page, the conversation and the
        phone each watch `agents`); one that began before the last change is never handed on."""
        key = watch.view, json.dumps(watch.args, sort_keys=True)
        at, task = self.reads.get(key, (-1, None))
        if task is None or task.done() or at != self.changes:
            task = asyncio.ensure_future(views.VIEWS[watch.view].read(self.db, watch.args))
            mine = self.reads[key] = self.changes, task

            def ended(t: asyncio.Task[dict]) -> None:
                if self.reads.get(key) is mine:
                    del self.reads[key]
                if not t.cancelled():
                    t.exception()  # every watch of it may have gone: nobody else looks

            task.add_done_callback(ended)
        return await asyncio.shield(task)  # a watch that goes does not end it for the others

    async def _watch(self, ws: ServerConnection, watch: ui.Watch, patches: bool = False) -> None:
        spec = views.VIEWS.get(watch.view)
        if spec is None:
            await _send(
                ws, ui.Outcome(request=watch.request, ok=False, code="invalid", message=f"Unknown view {watch.view}.")
            )
            return
        wake = asyncio.Event()
        self.changes += 1  # a new watch reads for itself: what is there now
        for table in spec.tables:
            self.wakes[table].add(wake)
        sent: dict[str, dict] = {}  # an incremental view's items as last sent, by id
        state = None
        last = None  # a whole view's data as last sent: the same data is not sent again
        text, count = "", 0  # with patches: the whole view as last sent or patched to, and how many were sent
        failed = None  # the error sent last, until a read works again
        try:
            while True:
                wake.clear()  # before the read: a change during it reads once more
                try:
                    data = await self._read(watch)
                except Exception as e:  # DB down: the next wake or interval reads again, so a failure never loops tight
                    log.exception("view %s failed", watch.view)
                    if (why := view_error(e)) != failed:  # the page says it is old, or did not load (board StatesWin)
                        await _send(
                            ws,
                            ui.Feed(request=watch.request, items=[], error=why)
                            if spec.incremental and not patches
                            else ui.View(request=watch.request, data={}, error=why),
                        )
                        failed = why
                else:
                    if patches:
                        whole = ui.View(request=watch.request, data=data).model_dump_json()
                        if whole != text or failed:
                            now = from_json(whole)["data"]  # exactly what the app holds after it
                            await ws.send(whole if last is None else _shorter(watch.request, count, last, now, whole))
                            text, last, count = whole, now, count + 1
                    elif not spec.incremental:
                        if data != last or failed:
                            await _send(ws, ui.View(request=watch.request, data=data))
                            last = data
                    else:
                        changed = [i for i in data["items"] if sent.get(i["id"]) != i]
                        now = {i["id"] for i in data["items"]}
                        # Older than the page's oldest item: it only fell off the page. The whole history: it is gone.
                        floor = "" if data.get("whole") else min((i["at"] for i in data["items"]), default="")
                        removed = [id for id, i in sent.items() if id not in now and i["at"] >= floor]
                        if changed or removed or data["state"] != state or not sent or failed:
                            await _send(
                                ws,
                                ui.Feed(
                                    request=watch.request,
                                    items=changed,
                                    removed=removed,
                                    state=None if data["state"] == state else data["state"],
                                ),
                            )
                        sent.update((i["id"], i) for i in changed)
                        for id in removed:
                            del sent[id]
                        state = data["state"]
                    failed = None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), spec.every)
        finally:
            for table in spec.tables:
                self.wakes[table].discard(wake)


def _shorter(request: UUID, count: int, old: dict, new: dict, whole: str) -> str:
    """The patch from `old` to `new`, or `whole` when the patch is not a quarter shorter or would not give `new` to the
    letter (a changed order of keys, 1 for true)."""
    edits = patch.edits(old, new)
    text = ui.Patch(request=request, after=count, edits=edits).model_dump_json()
    return text if len(text) * 4 <= len(whole) * 3 and to_json(patch.applied(old, edits)) == to_json(new) else whole


def view_error(e: Exception) -> str:
    """What the page says when its view did not load: a code and a plain reason, never another exception's text."""
    if isinstance(e, ops.OpError):  # its text is written for the owner
        return f"{e.code}: {e.message}"
    if isinstance(e, (OSError, httpx.TransportError)):
        return "db_unavailable: Clark's database is not answering."
    return "view_failed: the page's data could not be read."


async def serve(db, host: str = HOST, port: int = ui.PORT, *, api: Api | None = None) -> None:
    api = api or Api(db)
    logging.getLogger("websockets.server").addFilter(quiet_alive)
    async with ws_serve(api.handler, host, port, process_request=api.process_request) as listener:
        api.port = next(iter(listener.sockets)).getsockname()[1]
        async with asyncio.TaskGroup() as tg:
            for table in api.wakes:  # for the life of the process: no binding is ever added later
                tg.create_task(api.follow(table))
            api.listening.set()
            tg.create_task(proc.self_probe("ui-api", [f"http://{host}:{api.port}/alive"]))
