"""The external MCP server (D-CE, D-CG): streamable HTTP at `/mem` on 127.0.0.1:56335, reached as
`<site>/projects/clark/clark-mem` (`site` of clark.common.config) through the Worker and the tunnel's `^/mem` rule.
Every request carries an OAuth access token of the hosted sign-in project, issued to a client the owner granted; it is
checked here.

The SDK serves the protected-resource metadata at `/.well-known/oauth-protected-resource/projects/clark/clark-mem`
(RFC 9728, derived from the resource URL), which the tunnel does not reach; the same metadata is served at METADATA_PATH
too, under `/mem`, and the Worker maps the public well-known path onto it (`WELL_KNOWN_ORIGIN_PATH`). The 401's
`WWW-Authenticate` keeps naming the public URL.

The same tools serve Agents and `ui-api` on loopback (`loopback_app`, 127.0.0.1:56336, D-CD): no OAuth there; the
caller proves itself with keyring's `mem.loopback_key`."""

import asyncio
import hmac
import json
import logging
import re
import sys
import time
from collections.abc import Awaitable, Callable

import jwt
import keyring
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CallToolResult,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    ListToolsResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    ReadResourceResult,
    Resource,
    ResourceTemplate,
    TextContent,
    TextResourceContents,
    Tool,
)
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from clark.common import hosted
from clark.common.config import KEYRING_SERVICE, LOOPBACK_KEY, site, take_run
from clark.common.text import printable
from clark.kernel import permissions
from clark.kernel.audit import audit
from clark.memory.server import tools

log = logging.getLogger("clark.memory.server")

PORT = 56335  # the MCP port (D-CG); HOST and LOOPBACK_PORT live in loopback.py
PATH = "/mem"
RESOURCE_URL = f"{site()}/projects/clark/clark-mem"
METADATA_PATH = "/mem/.well-known/oauth-protected-resource"
UNLIMITED_BODY = sys.maxsize  # no request body cap (the SDK's default is 4 MiB); the SDK takes no None


class HostedVerifier:
    """A token of the hosted project (`hosted.Verifier`: ES256 against its JWKS, audience
    `authenticated`, not expired), whose `sub` is the owner set at setup's sign-in and which names an OAuth
    client (`client_id`) the owner granted (a `mem_clients` row, D-CL). Supabase issues OAuth client tokens as aal1
    whatever the consent's sign-in was (checked with a real token, 2026-12-10), so the second factor is in the grant:
    only an aal2 owner session makes one (`grants`). Anything else is None: the SDK answers 401."""

    def __init__(self, db, verifier: hosted.Verifier):
        self.db = db
        self.verifier = verifier

    async def owner(self) -> str | None:
        return (await self.db.setting("devices.auth")).get("owner_user_id")  # read per request: it may change

    async def verify_token(self, token: str) -> AccessToken | None:
        try:  # the token before the database: a bad token costs no read. Synchronous, and may fetch the key set
            # `decoded`, not `claims`: the device path's `claims` refuses OAuth client tokens, the only ones accepted
            # here
            claims = await asyncio.to_thread(self.verifier.decoded, token)
        except hosted.Refused as e:
            log.info("token refused: %s", e.reason)
            return None
        except jwt.PyJWKClientConnectionError:  # the key set could not be fetched: nothing is trusted, a plain 401
            log.warning("token not checked: the hosted project's key set could not be fetched")
            return None
        owner = await self.owner()
        if not owner:
            return None
        if claims["sub"] != owner or not claims.get("client_id"):
            log.info("token refused: %s", "not the owner" if claims["sub"] != owner else "no client_id")
            return None
        if not await self.db.select("mem_clients", client_id=str(claims["client_id"])):
            log.info("token refused: client %s has no grant", printable(str(claims["client_id"]), newlines=False))
            return None
        return AccessToken(
            token=token, client_id=str(claims["client_id"]), scopes=[], expires_at=claims["exp"], subject=claims["sub"]
        )


CONSENT_ORIGIN = site()  # the consent page's site (/projects/clark/oauth/consent/)
GRANTS_PATH = "/mem/grants"
CORS = {"Access-Control-Allow-Origin": CONSENT_ORIGIN, "Vary": "Origin"}
CLIENT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # Supabase client ids
NAME_MAX = 200


def grants_route(db, verifier: HostedVerifier) -> Route:
    """`POST /mem/grants` {client_id, client_name} from the consent page, before it approves: the owner's own aal2
    session token (`hosted.Verifier.claims`: aal2, no `client_id`) records the grant (D-CL). A client token, an aal1
    token or another user is refused 403. A bearer token, not a cookie, so no other site can make one for the owner;
    CORS lets the consent page read the answer."""

    async def grant(request: Request):
        if request.method == "OPTIONS":
            return Response(
                status_code=204,
                headers=CORS
                | {
                    "Access-Control-Allow-Methods": "POST",
                    "Access-Control-Allow-Headers": "authorization, content-type",
                    "Access-Control-Max-Age": "600",
                },
            )
        bearer = request.headers.get("authorization", "")
        try:
            claims = await asyncio.to_thread(verifier.verifier.claims, bearer.removeprefix("Bearer "))
        except hosted.Refused as e:
            return JSONResponse({"error": f"refused: {e.reason}"}, status_code=403, headers=CORS)
        except jwt.PyJWKClientConnectionError:
            return JSONResponse({"error": "the sign-in keys could not be fetched"}, status_code=503, headers=CORS)
        if claims["sub"] != await verifier.owner():
            return JSONResponse({"error": "refused: not the owner"}, status_code=403, headers=CORS)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            body = None
        client_id = body.get("client_id") if isinstance(body, dict) else None
        name = body.get("client_name") if isinstance(body, dict) else None
        if not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
            return JSONResponse({"error": "client_id must be the client's id"}, status_code=400, headers=CORS)
        name = printable(name, newlines=False)[:NAME_MAX] if isinstance(name, str) and name.strip() else client_id
        await db.insert_new("mem_clients", {"client_id": client_id, "client_name": name}, "client_id")
        log.info("client %s (%s) granted", client_id, name)
        return JSONResponse({"granted": client_id}, headers=CORS)

    return Route(GRANTS_PATH, grant, methods=["POST", "OPTIONS"])


ALL_RIGHTS = frozenset({"read", "write", "delete"})
OWNER_RIGHTS = ALL_RIGHTS | {"confirm"}  # memory_confirm: the owner (the Memory page) and Core (D-ER)
JSON = "application/json"
NAME_SHOWN = 100  # characters of a tool name an audit row keeps (the name is the caller's text)


class RateLimiter:
    """Calls a minute per client (setting `mem.rate_per_minute`, read on every call so a change applies at once): a
    token bucket of capacity `rate`, refilled `rate / 60` a second. External calls only; loopback is not limited."""

    def __init__(self, rate_of: Callable[[], Awaitable[int]], now: Callable[[], float] = time.monotonic):
        self.rate_of, self.now, self.rate = rate_of, now, 0
        self.buckets: dict[str, tuple[float, float]] = {}  # client_id -> (tokens, when)

    async def take(self, client_id: str) -> float | None:
        """None: allowed (one token used). Else the seconds until a token is back."""
        self.rate = rate = max(await self.rate_of(), 1)  # ponytail: a rate below 1 is read as 1; 0 would divide by zero
        now = self.now()
        tokens, then = self.buckets.get(client_id, (float(rate), now))
        tokens = min(float(rate), tokens + (now - then) * rate / 60)
        if tokens >= 1:
            self.buckets[client_id] = (tokens - 1, now)
            return None
        self.buckets[client_id] = (tokens, now)
        return (1 - tokens) * 60 / rate


async def rate_per_minute(db) -> int:
    return int(await db.setting("mem.rate_per_minute"))


async def _caller(db) -> tools.Caller:
    """The client's rights are read from its row on every request: a change applies at once."""
    token = get_access_token()
    assert token is not None  # the verifier let the request in
    rows = await db.select("mem_clients", client_id=token.client_id)
    rights = frozenset(rows[0]["rights"]) if rows else frozenset()  # a grant revoked meanwhile has none
    return tools.Caller(writer=f"client:{token.client_id}", rights=rights)


async def alive(request) -> PlainTextResponse:
    return PlainTextResponse("alive\n")


def mcp_app(db, url: str, *, verifier: hosted.Verifier | None = None, limiter: RateLimiter | None = None) -> Starlette:
    """The MCP app for the hosted project at `url` (setting `devices.auth.url`, read once at process start: a new
    hosted URL takes a restart of `memory`; the owner id is read per request)."""

    async def list_tools(ctx, params) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(
                    name=name,
                    description=description,
                    input_schema=(tools.OPEN_WRITE_SCHEMA if name == "memory_write" else schema),
                )
                for name, (description, schema, right) in tools.TOOLS.items()
                if right != "confirm"
            ]
        )

    limiter = limiter or RateLimiter(lambda: rate_per_minute(db))

    async def audited(client_id: str, kind: str, name: str, outcome: str) -> None:
        # never the arguments or the answer
        await audit(
            db,
            "mem.call",
            client_id,
            {"kind": kind, "name": printable(name, newlines=False)[:NAME_SHOWN], "outcome": outcome},
        )

    async def guarded(kind: str, name: str, run):
        """Every request for a tool, resource or prompt: the rate limit, the client's rights, one audit row (no memory
        text). A refusal is audited and raised on."""
        token = get_access_token()
        assert token is not None
        client_id = token.client_id
        if (wait := await limiter.take(client_id)) is not None:
            await audited(client_id, kind, name, "limited")
            raise MCPError(429, f"Rate limit: {limiter.rate} calls a minute", data={"retry_after": wait})
        try:
            result = await run(await _caller(db))
        except tools.Refused as e:
            await audited(client_id, kind, name, "error" if str(e) == tools.INTERNAL else "refused")
            raise
        await audited(client_id, kind, name, "ok")
        return result

    async def call_tool(ctx, params) -> CallToolResult:
        try:
            result = await guarded(
                "tool", params.name, lambda caller: tools.call(db, caller, params.name, params.arguments or {})
            )
        except tools.Refused as e:
            return CallToolResult(content=[TextContent(text=str(e))], is_error=True)
        return CallToolResult(content=[TextContent(text=json.dumps(result, ensure_ascii=False))])

    async def answered(kind: str, name: str, run):
        """`guarded` for resources and prompts, whose refusal is a protocol error (a tool's is its result)."""
        try:
            return await guarded(kind, name, run)
        except tools.Refused as e:
            raise MCPError(-32002 if isinstance(e, tools.NotFound) else -32602, str(e)) from None

    async def list_resources(ctx, params) -> ListResourcesResult:
        return ListResourcesResult(
            resources=[
                Resource(
                    name="recent",
                    uri="memory://recent",
                    mime_type=JSON,
                    description=f"The newest {tools.RECENT_RESOURCE_ROWS} active memories; use memory_search for more.",
                )
            ]
        )

    async def list_templates(ctx, params) -> ListResourceTemplatesResult:
        return ListResourceTemplatesResult(
            resource_templates=[
                ResourceTemplate(name=t.split("/")[2], uri_template=t, mime_type=JSON, description=f"{tool} by id")
                for t, tool in tools.RESOURCE_TEMPLATES.items()
            ]
        )

    async def read_resource(ctx, params) -> ReadResourceResult:
        uri = str(params.uri)
        data = await answered("resource", uri, lambda caller: tools.read_resource(db, caller, uri))
        return ReadResourceResult(
            contents=[TextResourceContents(uri=uri, mime_type=JSON, text=json.dumps(data, ensure_ascii=False))]
        )

    async def list_prompts(ctx, params) -> ListPromptsResult:
        return ListPromptsResult(
            prompts=[
                Prompt(name=name, arguments=[PromptArgument(name=arg, required=True)])
                for name, (arg, _) in tools.PROMPTS.items()
            ]
        )

    async def get_prompt(ctx, params) -> GetPromptResult:
        async def run(caller: tools.Caller) -> str:
            return tools.prompt_text(caller, params.name, params.arguments)

        text = await answered("prompt", params.name, run)
        return GetPromptResult(messages=[PromptMessage(role="user", content=TextContent(text=text))])

    issuer, resource = AnyHttpUrl(f"{url}/auth/v1"), AnyHttpUrl(RESOURCE_URL)
    # Supabase OAuth tokens carry aud `authenticated`
    auth = AuthSettings(
        issuer_url=issuer, resource_server_url=resource, required_scopes=[], validate_token_resource=False
    )
    (metadata,) = create_protected_resource_routes(resource, [issuer], [])
    server = Server(
        "clark-mem",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_list_resource_templates=list_templates,
        on_read_resource=read_resource,
        on_list_prompts=list_prompts,
        on_get_prompt=get_prompt,
    )
    checker = HostedVerifier(db, verifier or hosted.Verifier(url))
    return server.streamable_http_app(
        streamable_http_path=PATH,
        json_response=True,
        stateless_http=True,
        max_request_body_size=UNLIMITED_BODY,
        session_idle_timeout=None,
        max_sessions=None,
        # Host and Origin checks off: requests arrive with the tunnel's public host name, and none carries ambient
        # credentials a rebinding page could use; every MCP request needs the owner's bearer token.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        auth=auth,
        token_verifier=checker,
        custom_starlette_routes=[
            Route(METADATA_PATH, metadata.endpoint, methods=["GET", "OPTIONS"]),
            grants_route(db, checker),
            Route("/alive", alive),
        ],
    )


def loopback_key() -> str | None:
    return keyring.get_password(KEYRING_SERVICE, LOOPBACK_KEY)  # read per request: setup may make it later


async def loopback_caller(db, caller, task=None) -> tools.Caller:
    """`owner` has every right, `confirm` included; `agent:<slug>` as its row's `permissions.memory` says (absent:
    write, which holds read, write and delete, and also confirm for Core, the `human_channel` Agent; read: read only;
    none or any other value: nothing, as permissions.py's readers grant nothing for a wrong value), seeing the
    memories its `permissions.memory_sensitivity` allows (D-GC). `task`: the task it writes in."""
    if caller == "owner":
        return tools.Caller("owner", OWNER_RIGHTS)
    if not isinstance(caller, str) or not caller.startswith("agent:"):
        raise tools.Refused("caller must be owner or agent:<slug>")
    rows = await db.select("agents", slug=caller.removeprefix("agent:"))
    if not rows:
        raise tools.Refused(f"unknown agent {caller}")
    level = permissions.memory_level(rows[0])
    if level is None:
        raise tools.Refused(f"memory is off for {caller}")
    rights = frozenset({"read"}) if level == "read" else OWNER_RIGHTS if rows[0].get("human_channel") else ALL_RIGHTS
    return tools.Caller(caller, rights, permissions.memory_sees(rows[0]), task if isinstance(task, str) else None)


def loopback_app(db, stalled: Callable[[], bool] = lambda: False) -> Starlette:
    """`POST /call` with JSON {caller, tool, args, task} (`task` only from an Agent) and header X-Clark-Key: 200 with
    {"result": ...} or {"error": text}, 403 for a missing or wrong key. Bound to 127.0.0.1 only. A browser page cannot
    use it: the key header makes any cross-origin request a CORS preflight, which this app never answers with CORS
    headers. `/alive` answers 503 while `stalled()` (the worker's work path): the process's self-probe then writes
    no `alive` beat."""

    async def worker_alive(request) -> PlainTextResponse:
        return PlainTextResponse("stalled\n", status_code=503) if stalled() else await alive(request)

    async def call(request: Request) -> JSONResponse:
        want = loopback_key()
        given = request.headers.get("x-clark-key", "")
        if not want or not hmac.compare_digest(given.encode(), want.encode()):
            return JSONResponse({"error": "wrong or missing X-Clark-Key"}, status_code=403)
        take_run(request.headers)
        try:
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("tool"), str):
                raise tools.Refused("the body must be a JSON object {caller, tool, args}")
            caller = await loopback_caller(db, body.get("caller"), body.get("task"))
            return JSONResponse({"result": await tools.call(db, caller, body["tool"], body.get("args", {}))})
        except tools.Refused as e:
            return JSONResponse({"error": str(e)})
        except json.JSONDecodeError:
            return JSONResponse({"error": "the body must be a JSON object {caller, tool, args}"})
        except Exception as e:  # noqa: BLE001 - the caller gets a fixed text, the log the place
            tools.log_internal("loopback", e)
            return JSONResponse({"error": tools.INTERNAL})

    return Starlette(routes=[Route("/call", call, methods=["POST"]), Route("/alive", worker_alive)])
