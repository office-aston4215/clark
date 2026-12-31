"""The `mcp-host` listener on 127.0.0.1:PORT: `/server/<name>` is one Agent's own MCP session with the one process of a
shared stdio server, `/alive` the self-probe.

What an Agent may use, what waits for approval and which tools are pinned stay decided in the Agent's process
(`agent.mcp_client`): the host passes a server's tool list and answers on as they are. It is asked for a name only; the
command and the keyring values are its own reads. A server that ended ends every session with it, so an Agent sees what
it sees when its own copy ends. A call is passed on once and never repeated.

A caller proves itself with header `X-Clark-Key` = keyring `clark.core` `control.key` (read per connection); a request
with an `Origin` header (a browser page) gets no socket. Close codes: 4003 a wrong or missing key, 4404 not a shared
server, 1011 the server did not start or ended."""

import asyncio
import contextlib
import logging
from http import HTTPStatus
from urllib.parse import urlsplit

import anyio
from mcp import Client
from mcp.server.lowlevel import Server
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ListToolsRequest,
    ListToolsResult,
    PaginatedRequestParams,
    ToolListChangedNotification,
)
from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from clark.agent import mcp_client
from clark.common.config import control_key_ok
from clark.common.websocket_logging import quiet_alive
from clark.kernel import proc, shared_mcp
from clark.kernel.shared_mcp import PORT

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
REFUSED, UNKNOWN, ENDED = 4003, 4404, 1011
REASON_BYTES = 123  # what a close frame holds (RFC 6455 §5.5)


class _Shared:
    """One running server and the Agents connected to it; it ends with the last of them."""

    def __init__(self, row: dict, after: asyncio.Task | None):
        self.row, self.after = row, after  # `after`: the end of the process this one replaces
        self.sessions: dict[ServerConnection, ServerSession | None] = {}  # None until the Agent listed the tools
        self.ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
        self.over = asyncio.Event()
        self.task = asyncio.create_task(self._main())

    async def _main(self) -> None:
        name = self.row["name"]
        try:
            if self.after:
                await asyncio.wait([self.after])
            async with contextlib.AsyncExitStack() as stack:
                client = await mcp_client.connect(stack, self.row, self._on_message)
                self.ready.set_result(client)
                log.info("shared MCP server %s started", name)
                await self.over.wait()
        except Exception as e:  # noqa: BLE001 - the Agents are told; the host and its other servers go on
            log.warning("shared MCP server %s failed: %s", name, mcp_client.why(e))
            if not self.ready.done():
                self.ready.set_exception(RuntimeError(mcp_client.why(e)))
                self.ready.exception()  # read here: every Agent that waited may be gone
        finally:
            self.over.set()

    async def _on_message(self, message) -> None:
        if isinstance(message, ToolListChangedNotification):
            for session in [s for s in self.sessions.values() if s]:
                await session.send_tool_list_changed()  # to a closed one it is dropped

    def leave(self, ws: ServerConnection) -> None:
        del self.sessions[ws]
        if not self.sessions:
            self.over.set()
            if not self.ready.done():  # still starting (or never answering): nothing waits on `over` yet
                self.task.cancel()

    async def ask(self, request, answer):
        """One request to the server, passed on once."""
        try:
            return await self.ready.result().session.send_request(request, answer)
        except MCPError as e:
            if e.error.code == CONNECTION_CLOSED:
                self.over.set()
            raise
        except (anyio.ClosedResourceError, anyio.BrokenResourceError):
            self.over.set()
            raise MCPError(CONNECTION_CLOSED, "Connection closed") from None
        except Exception as e:  # noqa: BLE001 - an answer that breaks the protocol: the SDK would log it whole
            raise MCPError(INTERNAL_ERROR, mcp_client.why(e)) from None


class McpHost:
    def __init__(self, db):
        self.db = db
        # By name and everything the server was started with, its keyring values included: Agents share one only when
        # they would have started the same one.
        self.servers: dict[tuple, _Shared] = {}

    async def process_request(self, connection: ServerConnection, request):
        path = urlsplit(request.path).path
        if path == "/alive":
            return connection.respond(HTTPStatus.OK, "alive\n")
        return None if path.startswith("/server/") else connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")

    async def _row(self, name: str) -> dict | None:
        rows, shared = await asyncio.gather(self.db.select("mcp_servers", name=name), shared_mcp.names(self.db))
        return rows[0] if rows and rows[0]["enabled"] and rows[0]["transport"] == "stdio" and name in shared else None

    def _join(self, row: dict, config: tuple, ws: ServerConnection) -> _Shared:
        server = self.servers.get(config)
        if server is None or server.over.is_set():
            server = self.servers[config] = _Shared(row, server and server.task)
            server.task.add_done_callback(lambda _: self.servers.get(config) is server and self.servers.pop(config))
        server.sessions[ws] = None
        return server

    async def handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None  # the handshake is done
        if not control_key_ok(ws.request.headers):
            await ws.close(REFUSED, "wrong or missing X-Clark-Key")
            return
        row = await self._row(urlsplit(ws.request.path).path.removeprefix("/server/"))
        if row is None:
            await ws.close(UNKNOWN, "not a shared server")
            return
        if (config := mcp_client._config(row)) is None:
            await ws.close(ENDED, "the keyring cannot be read")
            return
        server = self._join(row, (row["name"], *config), ws)
        session = asyncio.ensure_future(self._session(server, ws))
        ends = [asyncio.ensure_future(ws.wait_closed()), asyncio.ensure_future(server.over.wait())]
        try:
            await asyncio.wait({session, *ends}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            server.leave(ws)
            for task in (session, *ends):
                task.cancel()
            results = await asyncio.gather(session, *ends, return_exceptions=True)
        if isinstance(results[0], Exception):
            log.warning("a session with shared MCP server %s failed: %s", row["name"], mcp_client.why(results[0]))
        failed = server.ready.exception() if server.ready.done() and not server.ready.cancelled() else None
        reason = str(failed) if failed else "the server ended"
        await ws.close(ENDED, reason.encode()[:REASON_BYTES].decode(errors="ignore"))

    async def _session(self, server: _Shared, ws: ServerConnection) -> None:
        await asyncio.shield(server.ready)

        async def list_tools(ctx, params: PaginatedRequestParams | None) -> ListToolsResult:
            server.sessions[ws] = ctx.session
            cursor = params.cursor if params else None
            return await server.ask(ListToolsRequest(params=PaginatedRequestParams(cursor=cursor)), ListToolsResult)

        async def call_tool(ctx, params: CallToolRequestParams) -> CallToolResult:
            asked = CallToolRequestParams(name=params.name, arguments=params.arguments)  # not the Agent's `_meta`
            return await server.ask(CallToolRequest(params=asked), CallToolResult)

        relay = Server(server.row["name"], on_list_tools=list_tools, on_call_tool=call_tool)
        with contextlib.suppress(ConnectionClosed):
            await ws.send(mcp_client.HOST_READY)
            async with mcp_client.ws_streams(ws) as (read, write):
                await relay.run(read, write, relay.create_initialization_options())

    async def close(self) -> None:
        for server in list(self.servers.values()):
            server.over.set()
        await asyncio.gather(*(s.task for s in self.servers.values()), return_exceptions=True)


def listen(host: McpHost, address: str = HOST, port: int = PORT):
    """No Origin allowed, no message size cap (D-Z). No keepalive pings: on loopback a process that ends closes its
    socket at once, and an Agent whose loop is busy must not lose a call."""
    logging.getLogger("websockets.server").addFilter(quiet_alive)
    return ws_serve(
        host.handler,
        address,
        port,
        process_request=host.process_request,
        origins=[None],
        max_size=None,
        compression=None,
        ping_interval=None,
    )


async def main(db) -> None:
    host = McpHost(db)
    try:
        async with listen(host):
            await proc.self_probe("mcp-host", [f"http://{HOST}:{PORT}/alive"])
    finally:
        await host.close()
