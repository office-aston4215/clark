"""The generic MCP connector: every server the Agent's `permissions.mcp` lists is started for the life of the
executor, and each of its tools becomes a ToolSpec that goes through the same gate, ledger and audit as a built-in one.

Each server lives in its own asyncio task, because the SDK's streams must be entered and left by one task. A server
that fails to start is skipped; one that is down is started again at its next call or the next run. A call has no time
limit (ruling 1); an HTTP server is cut only when it is silent for MCP_HTTP_SILENCE_SECONDS. A stdio server the owner
marked as shared runs in `mcp-host` (`clark.mcp_host`); all else about it stays here. Secrets (env values, access
tokens, OAuth tokens and client secrets) are in keyring `clark.core` and never reach a log, a row or the model."""

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Literal

import anyio
import httpx2
import keyring
from keyring.errors import PasswordDeleteError
from mcp import Client, StdioServerParameters
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.exceptions import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage
from mcp_types import (
    CONNECTION_CLOSED,
    INVALID_REQUEST,
    Tool,
    ToolListChangedNotification,
    jsonrpc_message_adapter,
)
from pydantic import ValidationError
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.connection import Connection
from websockets.exceptions import ConnectionClosed

from clark.common.config import KEYRING_SERVICE, api_host, control_key
from clark.common.text import fenced, printable
from clark.kernel import shared_mcp
from clark.kernel.db import Db
from clark.kernel.permissions import allowed_mcp
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

log = logging.getLogger(__name__)
# its tracebacks quote token answers; `_Provider` tells the reason
logging.getLogger("mcp.client.auth").setLevel(logging.CRITICAL)

MCP_HTTP_SILENCE_SECONDS = 120  # ruling 1: the HTTP client's read timeout, never a bound on a call
MCP_REDIRECT = f"https://{api_host()}/ui/mcp/callback"  # ui-api, through the tunnel (Connections page)
MCP_APPROVED_SECONDS = 300  # an approved call waits for its server's start this long, counted from the start
MCP_START_SECONDS = 30  # a run's first turn waits this long (once) for the servers; a slower one keeps starting
# A changed server waits this long for the old one to end (it may hold a port or a lock file), then starts anyway: an
# HTTP server that hangs takes MCP_HTTP_SILENCE_SECONDS to close.
MCP_CLOSE_WAIT_SECONDS = 10
NAME_LIMIT = 64  # the longest tool name the providers take
CHUNK = 1000  # characters of one keyring entry of OAuth JSON (the Windows limit is 1280)
CHUNKED = "#chunks:"
SESSION_OVER = (INVALID_REQUEST, "Session terminated")  # the SDK's words for a 404 to a request that names a session
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}  # the only hosts a server may be reached at over http://
HTTP_CONNECT_SECONDS = 30  # the httpx connect, write and pool timeouts (not a call bound)
HOST_URL = f"ws://127.0.0.1:{shared_mcp.PORT}/server/"
HOST_READY = "ready"  # `mcp-host`'s first frame: the server runs, and MCP follows
HOST_RETRY_SECONDS = 1  # between tries to reach `mcp-host`
HOST_WAIT_SECONDS = 60  # one not there may be starting: the supervisor sees a new setting within 30 s, then starts it


def mcp_tool_name(server: str, tool: str) -> str:
    """`mcp__<server>__<tool>` with characters outside [A-Za-z0-9_-] as `_`; over 64 characters it ends in a 6-hex
    hash of the full name. The original `mcp.<server>.<tool>` rides in ToolSpec.permission."""
    full = f"mcp__{server}__{tool}"
    name = re.sub(r"[^A-Za-z0-9_-]", "_", full)
    if len(name) <= NAME_LIMIT:
        return name
    return f"{name[: NAME_LIMIT - 7]}_{hashlib.sha256(full.encode()).hexdigest()[:6]}"


HASHED = {"name", "title", "description", "input_schema", "output_schema", "annotations"}  # never `_meta`
# what a change is called -> the field
PARTS = {
    "title": "title",
    "description": "description",
    "inputs": "input_schema",
    "outputs": "output_schema",
    "hints": "annotations",
}


def _data(tool: Tool, fields: set[str]) -> dict:
    return tool.model_dump(mode="json", by_alias=True, include=fields, exclude_none=True)


def _digest(tool: Tool, fields: set[str]) -> str:
    return hashlib.sha256(json.dumps(_data(tool, fields), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def tool_hash(tool: Tool) -> str:
    """SHA-256 of the tool's definition as canonical JSON (D-EM). `annotations` is in it because `readOnlyHint`
    decides the spec's `effect`; absent fields are left out, so an SDK that adds an optional field moves no hash."""
    return _digest(tool, HASHED)


# Unicode's Default_Ignorable_Code_Point (DerivedCoreProperties.txt): they show nothing, though Python calls most of
# them printable. And U+2800, the braille pattern without dots.
_UNSEEN = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164"
    r"\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def _plain(text: str) -> str:
    """One line in which every character shows: what does not (a line break, a direction mark, a tag) as `\\u{hex}`."""
    return "".join(c if c.isprintable() and not _UNSEEN.match(c) else f"\\u{{{ord(c):x}}}" for c in text)


def shown(text: str) -> str:
    """A server's text with every character to see and its line breaks kept. A backslash is doubled, so it is never read
    as a `_plain` one."""
    return "\n".join(_plain(line) for line in text.replace("\\", "\\\\").split("\n"))


def definition(tool: Tool) -> list[str]:
    """Everything `tool_hash` covers, as lines the owner reads before accepting it. Two definitions have the same lines
    only when they have the same hash: each line starts with what it is, and nothing the server wrote can end a line."""

    def text(label: str, value: str) -> list[str]:
        return [f"{label}: {line}" for line in shown(value).split("\n")]

    def data(value) -> str:
        return _plain(json.dumps(value, sort_keys=True, ensure_ascii=False))

    d = _data(tool, HASHED)
    schema = dict(d["inputSchema"])
    inputs, required = schema.get("properties"), schema.get("required")
    if inputs and isinstance(inputs, dict):
        del schema["properties"]
    else:  # none, or not a schema: `Inputs also` shows it as it is
        inputs = {}
    needed = required if isinstance(required, list) else []
    lines = text("Name", d["name"])
    lines += text("Title", d["title"]) if "title" in d else []
    lines += text("Description", d["description"]) if "description" in d else []
    lines += [f"Input {data(n)}{', required' if n in needed else ''}: {data(inputs[n])}" for n in sorted(inputs)]
    lines.append(f"Inputs also: {data(schema)}")
    lines += [
        f"{label}: {data(d[key])}" for label, key in (("Output", "outputSchema"), ("Hints", "annotations")) if key in d
    ]
    return lines


def tool_pin(tool: Tool) -> dict:
    """One `mcp_servers.tool_pins` value; the description, the definition and each part's hash are kept so that the
    Connections page's test can show what changed."""
    return {
        "hash": tool_hash(tool),
        "description": tool.description or "",
        "definition": definition(tool),
        "parts": {part: _digest(tool, {field}) for part, field in PARTS.items()},
    }


def drift(pin: dict, tool: Tool) -> list[str]:
    """The parts of the tool that are not as pinned."""
    if pin["hash"] == tool_hash(tool):
        return []
    if "parts" not in pin:  # pinned before the parts were kept
        # the rest cannot be compared: it may have changed too
        return ["description", "definition"] if pin["description"] != (tool.description or "") else ["definition"]
    return [part for part, field in PARTS.items() if pin["parts"][part] != _digest(tool, {field})]


def env_key(server: str, key: str) -> str:
    return f"mcp.{server}.env.{key}"


def _oauth_entries(name: str) -> tuple[str, str, str]:
    return f"mcp.{name}.oauth.tokens", f"mcp.{name}.oauth.client", f"mcp.{name}.oauth.server"


def _token_entry(name: str) -> str:
    return f"mcp.{name}.token"


def _generation_entry(name: str) -> str:
    return f"mcp.{name}.sign_in"


def generation(name: str) -> str | None:
    """Which sign-in the server is at: a random id, new whenever the owner replaces or forgets one, and no secret. It
    stays when the server is removed: a process that still runs the old one must not store its tokens again. None: a
    sign-in from before there were generations."""
    return keyring.get_password(KEYRING_SERVICE, _generation_entry(name))


class KeyringTokenStorage:
    """The SDK's TokenStorage in keyring: `mcp.<name>.oauth.tokens` (the tokens and their absolute `expires_at`),
    `mcp.<name>.oauth.client` (JSON; `own`: the owner registered it, `put_client`) and `mcp.<name>.oauth.server` (the
    authorization server's metadata, for a refresh by a process that did not sign in). A value over CHUNK characters is
    split over `<entry>.0..n` (Windows takes at most 2560 bytes, 1280 UTF-16 characters, per entry); the entry then
    holds `#chunks:n`.

    Each entry names the address and the `generation` it belongs to and is no entry for another one: an Agent that
    still runs the old sign-in may refresh its tokens after `forget_sign_in`; its storage, made before,
    then stores nothing."""

    def __init__(self, name: str, url: str):
        (self._tokens, self._client, self._server), self._url = _oauth_entries(name), url
        self._name, self._generation = name, generation(name)

    def _own(self, entry: str) -> dict:
        data = json.loads(_get(entry) or "{}")  # one from before the address was kept has none
        mine = data.get("server_url", self._url) == self._url and data.get("generation") == self._generation
        return data if mine else {}

    def check(self) -> None:
        """Raises when the owner has replaced or forgotten the sign-in this storage was made for."""
        if generation(self._name) != self._generation:
            raise _Said("the sign-in was replaced or removed on the Connections page")

    def _store(self, entry: str, data: dict) -> None:
        self.check()
        _put(entry, json.dumps(data | {"server_url": self._url, "generation": self._generation}))
        try:
            self.check()
        except _Said:  # replaced during the write: nothing reads what was written, and it does not stay either
            if json.loads(_get(entry) or "{}").get("generation") == self._generation:
                _drop(entry)
            raise

    async def get_tokens(self) -> OAuthToken | None:
        data = self._own(self._tokens)
        return OAuthToken.model_validate_json(data["tokens"]) if data else None

    async def expires_at(self) -> float | None:
        return self._own(self._tokens).get("expires_at")

    async def set_tokens(self, tokens: OAuthToken) -> None:
        at = time.time() + tokens.expires_in if tokens.expires_in else None
        self._store(self._tokens, {"tokens": tokens.model_dump_json(exclude_none=True), "expires_at": at})

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = self._own(self._client)
        info = OAuthClientInformationFull.model_validate(data) if data else None
        # a client registered for another redirect (the loopback one before the Connections page) registers again
        return info if info and [str(u) for u in info.redirect_uris or []] == [MCP_REDIRECT] else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        if not self.own_client():  # the owner's stays
            self._store(self._client, client_info.model_dump(mode="json", exclude_none=True))

    def own_client(self) -> dict | None:
        """The client the owner registered at the server (`put_client`)."""
        data = self._own(self._client)
        return data if data.get("own") else None

    def bind(self, token_endpoint: str) -> None:
        """Called before a token request: the owner's client belongs to one token endpoint, the one it was given for or
        else the first it is used at. Its secret, a code and a refresh token go to no other, whatever the MCP server's
        metadata names later."""
        self.check()
        if (data := self.own_client()) is None:
            return
        if (known := data.get("token_endpoint")) is None:
            self._store(self._client, data | {"token_endpoint": token_endpoint})
        elif known != token_endpoint:
            raise _Said(
                "the server now names another authorization server than the one your OAuth client was entered for, so "
                "nothing was sent to it; if the change is right, enter the OAuth client again on the Connections page"
            )

    def get_server(self) -> OAuthMetadata | None:
        data = self._own(self._server)
        return OAuthMetadata.model_validate_json(data["metadata"]) if data else None

    def set_server(self, metadata: OAuthMetadata) -> None:
        self._store(self._server, {"metadata": metadata.model_dump_json(exclude_none=True)})


def _parts_of(entry: str, marker: str | None) -> list[str]:
    """The part entries a marker `#chunks:<generation>:<n>` names."""
    if not marker or not marker.startswith(CHUNKED):
        return []
    generation, count = marker[len(CHUNKED) :].split(":")
    return [f"{entry}.{generation}.{i}" for i in range(int(count))]


def _get(entry: str) -> str | None:
    value = keyring.get_password(KEYRING_SERVICE, entry)
    if value and value.startswith(CHUNKED):
        parts = [keyring.get_password(KEYRING_SERVICE, p) for p in _parts_of(entry, value)]
        return None if None in parts else "".join(parts)  # type: ignore[arg-type]
    return value


def _delete(entries: list[str]) -> None:
    for e in entries:
        with contextlib.suppress(PasswordDeleteError):
            keyring.delete_password(KEYRING_SERVICE, e)


def _put(entry: str, text: str) -> None:
    """The new value's parts go under a new generation name, the marker that names them last, the old generation's
    parts after: a write that is refused or cut off leaves the old value whole and readable."""
    old = keyring.get_password(KEYRING_SERVICE, entry)
    chunks = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)] if len(text) > CHUNK else []
    marker = f"{CHUNKED}{secrets.token_hex(3)}:{len(chunks)}"
    for part, chunk in zip(_parts_of(entry, marker), chunks, strict=True):
        keyring.set_password(KEYRING_SERVICE, part, chunk)
    keyring.set_password(KEYRING_SERVICE, entry, marker if chunks else text)
    _delete(_parts_of(entry, old))


def _drop(entry: str) -> None:
    _delete([*_parts_of(entry, keyring.get_password(KEYRING_SERVICE, entry)), entry])


def forget_env(name: str, keys) -> None:
    for k in keys:
        _drop(env_key(name, k))


def forget_sign_in(name: str) -> None:
    """The OAuth sign-in, the owner's own client and the access token: all that proves Clark at one address. What still
    runs with them ends (`_config`) and can store none again (`KeyringTokenStorage`)."""
    entries = (*_oauth_entries(name), _token_entry(name))
    if any(keyring.get_password(KEYRING_SERVICE, e) for e in entries):
        _new_generation(name)  # first: a write that comes between is dropped or read by nobody
    for entry in entries:
        _drop(entry)


def _new_generation(name: str) -> str:
    keyring.set_password(KEYRING_SERVICE, _generation_entry(name), new := secrets.token_hex(8))
    return new


def put_token(name: str, url: str, token: str) -> None:
    """An access token the owner made at the server: sent as `Authorization: Bearer` in place of an OAuth sign-in."""
    forget_sign_in(name)
    _put(_token_entry(name), json.dumps({"token": token, "server_url": url, "generation": _new_generation(name)}))


def put_client(name: str, url: str, client_id: str, client_secret: str, token_endpoint: str | None = None) -> None:
    """An OAuth client the owner registered, for a server that registers none by itself. `token_endpoint`: the only one
    its secret may go to; None: the one of the first sign-in (`KeyringTokenStorage.bind`). No scope is kept: the scopes
    are the server's to name at each sign-in."""
    forget_sign_in(name)
    client = OAuthClientInformationFull(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uris=[MCP_REDIRECT],  # type: ignore[list-item]
        token_endpoint_auth_method="client_secret_post",
    )
    entry = client.model_dump(mode="json", exclude_none=True) | {
        "server_url": url,
        "own": True,
        "token_endpoint": token_endpoint,
        "generation": _new_generation(name),
    }
    _put(_oauth_entries(name)[1], json.dumps(entry))


def token_of(name: str, url: str) -> str | None:
    data = json.loads(_get(_token_entry(name)) or "{}")
    mine = data.get("server_url") == url and data["generation"] == generation(name)
    return data["token"] if mine else None  # never one address's token at another


def credential(name: str, url: str) -> Literal["token", "client"] | None:
    """What the owner gave for the server at `url`: "token", "client", or None (it signs in by itself or needs none)."""
    if token_of(name, url):
        return "token"
    return "client" if KeyringTokenStorage(name, url).own_client() else None


def forget(name: str, env_keys: list[str]) -> None:
    """Removes every keyring entry of a server (the Connections page's remove)."""
    forget_env(name, env_keys)
    forget_sign_in(name)


# what the SDK says of a refused request, before the answer's body that follows
_REFUSED = re.compile(
    r"(Token exchange failed|Registration failed|Protected resource metadata request failed)[: (]+(?:HTTP )?(\d{3})\b",
    re.IGNORECASE,
)


_SAID = ("error", "error_description")  # RFC 6749 §5.2: all of a refusal's body that says why
# characters of the answer read as JSON: one that says why is short, and a huge or deep one is not parsed
_SAID_LIMIT = 8192


def _said(e: Exception) -> str:
    """Why a refusal says it refused: the `error` and `error_description` of an OAuth error answer and nothing else of
    it, since the rest can be a token, a cookie or a whole page. Empty when the answer is not one of those."""
    text = str(e)
    at = text.find("{")
    try:
        answer = json.loads(text[at : at + _SAID_LIMIT]) if at >= 0 else None
    except (ValueError, RecursionError):  # not JSON, cut off by the limit, or nested past the parser's depth
        return ""
    if not isinstance(answer, dict):
        return ""
    return "; ".join(
        f"{k}={printable(str(answer[k]), newlines=False)[:200]}" for k in _SAID if isinstance(answer.get(k), str)
    )


class _Said(OAuthTokenError):
    """A failure whose words are Clark's own."""


def _secure(url: httpx2.URL) -> bool:
    return url.scheme == "https" or url.host in LOCAL_HOSTS


def _safe(e: Exception, interactive: bool, name: str = "") -> OAuthFlowError:
    """The same failure without what the server answered (a token answer can hold anything): the step and the status.
    A refusal's own `error`/`error_description` goes to the log, so the owner can be told what to change; the server is
    named by its name, never by its address, which can carry userinfo."""
    kind = type(e) if isinstance(e, OAuthFlowError) else OAuthFlowError
    if isinstance(e, _Said):
        kind, text = OAuthTokenError, str(e)
        log.warning("MCP server %s: %s", name, text)
    elif refused := _REFUSED.match(str(e)):
        text = f"{refused[1]} (HTTP {refused[2]})"
        log.warning(
            "MCP server %s refused the sign-in: %s; it said %s", name, text, _said(e) or "nothing that says why"
        )
    elif isinstance(e, OAuthTokenError):
        text = "the server's token answer cannot be used"
    elif isinstance(e, OAuthRegistrationError):
        text = "the server's registration answer cannot be used"
    else:
        text = "the sign-in could not be completed"
    return kind(text if interactive else f"{text}; sign in with Test on the Connections page")


class _Provider(OAuthClientProvider):
    """The executor never signs in, so a stored token must never be sent blind: the SDK loads tokens without an expiry
    (always valid) and a 401 then starts a full sign-in. With an expiry the SDK refreshes first; one past or unknown
    (but a refresh token is there) counts as expired."""

    name = ""  # the server's name, for the log: never its address, which can carry userinfo

    async def _initialize(self) -> None:
        await super()._initialize()
        tokens, storage = self.context.current_tokens, self.context.storage
        if tokens and tokens.refresh_token and isinstance(storage, KeyringTokenStorage):
            self.context.token_expiry_time = await storage.expires_at() or 1.0  # 0 would read as "no expiry"
            # without it the SDK refreshes at the MCP server's own host, which is often not the authorization server
            self.context.oauth_metadata = self.context.oauth_metadata or storage.get_server()

    async def _exchange_token_authorization_code(self, auth_code: str, code_verifier: str) -> httpx2.Request:
        return self._bound(await super()._exchange_token_authorization_code(auth_code, code_verifier))

    async def _refresh_token(self) -> httpx2.Request:
        return self._bound(await super()._refresh_token())

    def _bound(self, request: httpx2.Request) -> httpx2.Request:
        """A token request that may be sent (`KeyringTokenStorage.bind`)."""
        client = self.context.client_info
        if client and client.client_secret and not _secure(request.url):
            raise _Said("the authorization server is not reached over https, so the client secret is not sent")
        if isinstance(self.context.storage, KeyringTokenStorage):
            self.context.storage.bind(str(request.url))
        return request

    async def _handle_token_response(self, response: httpx2.Response) -> None:
        # Slack refuses with HTTP 200 and `{"ok": false, "error": "bad_client_secret"}`
        with contextlib.suppress(ValueError):
            answer = json.loads(await response.aread())
            if isinstance(answer, dict) and "access_token" not in answer and response.status_code == 200:
                code = answer.get("error")
                if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,60}", code):
                    raise _Said(f"the server refused the sign-in: {code}")
        await super()._handle_token_response(response)
        if self.context.oauth_metadata and isinstance(self.context.storage, KeyringTokenStorage):
            self.context.storage.set_server(self.context.oauth_metadata)

    async def _auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        """The SDK's flow; its errors leave it in safe words, since the transport logs them whole too."""
        flow = super()._auth_flow(request)
        try:
            outgoing = await anext(flow)
            while True:
                outgoing = await flow.asend((yield outgoing))
        except StopAsyncIteration:
            return
        except (OAuthFlowError, ValidationError) as e:
            raise _safe(e, self.context.redirect_handler is not None, self.name) from None
        finally:
            await flow.aclose()


class _Bearer(httpx2.Auth):
    """The owner's access token, on requests to the server's own origin and on no other."""

    def __init__(self, url: str, token: str):
        self._url, self._token = httpx2.URL(url), token
        if not _secure(self._url):
            raise RuntimeError("an access token is sent over https only; change the address")

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response]:
        own, to = self._url, request.url
        if (to.scheme, to.host, to.port) == (own.scheme, own.host, own.port):
            request.headers["Authorization"] = f"Bearer {self._token}"
        else:
            request.headers.pop("Authorization", None)
        response = yield request
        if response.status_code == 401:  # in Clark's words: the SDK's are "Server returned an error response"
            raise OAuthFlowError("the server refused the access token (HTTP 401); replace it on the Connections page")


def oauth_provider(
    name: str,
    url: str,
    redirect: Callable[[str], Awaitable[None]] | None = None,
    callback: Callable[[], Awaitable] | None = None,
) -> OAuthClientProvider:
    """The sign-in of an HTTP server. Without `redirect` and `callback` (an executor) it refreshes stored tokens but
    cannot sign in: that is the Connections page's test."""
    # `web`, not the SDK's `native` default: the redirect is a remote https address, not a loopback one (OIDC
    # Registration §2). `none` says outright how the token request is authenticated - PKCE and no secret - so it does
    # not rest on the server echoing a method back: an answer that leaves it out would be read as "no client
    # authentication" while RFC 7591 §2 makes the registered default `client_secret_basic`, and the token request would
    # then be refused as an unauthenticated confidential client.
    metadata = OAuthClientMetadata(
        client_name="Clark",
        redirect_uris=[MCP_REDIRECT],  # type: ignore[list-item]
        application_type="web",
        token_endpoint_auth_method="none",
    )
    provider = _Provider(url, metadata, KeyringTokenStorage(name, url), redirect, callback)
    provider.name = name
    return provider


async def _session_over(response: httpx2.Response) -> None:
    """A 404 to a request that names a session means the server no longer has it and did nothing (MCP 2025-11-25,
    Session Management). Servers word it differently in the body; without its type the SDK gives SESSION_OVER for
    all."""
    if response.status_code == 404 and "mcp-session-id" in response.request.headers:
        response.headers.pop("content-type", None)


@contextlib.asynccontextmanager
async def ws_streams(ws: Connection):
    """The SDK's pair of streams over one WebSocket: a frame is a JSON-RPC message. Used by both ends."""
    incoming, read = anyio.create_memory_object_stream[SessionMessage | Exception](0)
    write, outgoing = anyio.create_memory_object_stream[SessionMessage](0)

    async def receive() -> None:
        async with incoming:  # its end is the end of the session
            with contextlib.suppress(ConnectionClosed, anyio.BrokenResourceError):
                async for raw in ws:
                    await incoming.send(SessionMessage(jsonrpc_message_adapter.validate_json(raw, by_name=False)))

    async def send() -> None:
        async with outgoing:
            with contextlib.suppress(ConnectionClosed):  # `receive` ends the session
                async for m in outgoing:
                    await ws.send(m.message.model_dump_json(by_alias=True, exclude_unset=True))

    async with anyio.create_task_group() as tg:
        tg.start_soon(receive)
        tg.start_soon(send)
        try:
            yield read, write
        finally:
            tg.cancel_scope.cancel()


@contextlib.asynccontextmanager
async def _shared(name: str):
    """A session with the server's one process in `mcp-host`. The host can be starting (Clark starts, sharing was just
    turned on, or it is being restarted), so it is tried for HOST_WAIT_SECONDS."""
    until = time.monotonic() + HOST_WAIT_SECONDS
    while True:
        try:  # no system proxy, which would see the key; no size cap (D-Z); no pings: see `mcp_host.server.listen`
            ws = await ws_connect(
                HOST_URL + name,
                additional_headers={"X-Clark-Key": control_key() or ""},
                proxy=None,
                max_size=None,
                compression=None,
                ping_interval=None,
            )
            break
        except OSError:
            if time.monotonic() >= until:
                raise RuntimeError("the mcp-host process is not running") from None
            await asyncio.sleep(HOST_RETRY_SECONDS)
    async with ws:
        try:
            await ws.recv()  # HOST_READY
        except ConnectionClosed as e:
            raise RuntimeError(e.rcvd.reason if e.rcvd else "the mcp-host process ended") from None
        async with ws_streams(ws) as streams:
            yield streams


async def connect(stack: contextlib.AsyncExitStack, row: dict, handler=None, redirect=None, callback=None) -> Client:
    """A started, initialised client of one server row; everything it opens is left with `stack`. `redirect` and
    `callback` are the interactive sign-in of the Connections page's test."""
    if row.get("shared"):
        target = _shared(row["name"])
    elif row["transport"] == "stdio":
        env = {}
        for key in row["env_keys"]:
            value = keyring.get_password(KEYRING_SERVICE, env_key(row["name"], key))
            if value is None:
                raise RuntimeError(f"the keyring has no value for {key}; set it on the Connections page")
            env[key] = value
        target = StdioServerParameters(command=row["command"], args=row["args"], env=env)
    else:
        token = token_of(row["name"], row["url"])
        http = httpx2.AsyncClient(
            auth=_Bearer(row["url"], token) if token else oauth_provider(row["name"], row["url"], redirect, callback),
            timeout=httpx2.Timeout(HTTP_CONNECT_SECONDS, read=MCP_HTTP_SILENCE_SECONDS),
            event_hooks={"response": [_session_over]},
        )
        await stack.enter_async_context(http)
        target = streamable_http_client(row["url"], http_client=http)
    # mode "legacy": the initialize handshake. A 2026-07-28 connection delivers `tools/list_changed` only through a
    # `subscriptions/listen` stream, which the connector does not open; the handshake era pushes it as a notification.
    return await stack.enter_async_context(Client(target, message_handler=handler, mode="legacy"))


def _text(result) -> str:
    parts = [b.text if b.type == "text" else f"[{b.type} content not shown]" for b in result.content]
    if not parts and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, ensure_ascii=False)]
    return "\n".join(parts)


def _config(row: dict) -> tuple | None:
    """What a server was started with, with its env values and its sign-in's generation: a row that gives another
    one is another server. None when the keyring cannot be read: that is one server's trouble, never the others' or the
    Agent's."""
    try:
        env = tuple((k, keyring.get_password(KEYRING_SERVICE, env_key(row["name"], k))) for k in row["env_keys"])
        if row["transport"] == "http":  # a sign-in alone, with nothing replaced, is no other server
            env += (("", generation(row["name"])),)
    except Exception as e:  # noqa: BLE001 - a new server's start reads it again and reports the failure
        log.warning("reading the keyring for MCP server %s failed: %s", row["name"], type(e).__name__)
        return None
    return row["transport"], row.get("command"), row.get("url"), tuple(row["args"] or ()), env, bool(row.get("shared"))


class _Server:
    """One configured server: its task, its last tool list (kept while it is dead, so the next call restarts it)."""

    def __init__(self, owner: "McpServers", row: dict):
        self.owner, self.row, self.name = owner, row, row["name"]
        self.config = _config(row)
        self.gone: str | None = None  # why the owner's change ended it: "removed", "turned off", "changed"
        self._calls: set[asyncio.Future] = set()  # the calls in progress
        self.after: asyncio.Task | None = None  # the end of the server this one replaces
        self.client: Client | None = None
        self.was_up = False  # it ran once: a later start is a restart, not the end of the owner's change
        self.raw: list = []  # the server's tools as last listed
        self.pins: dict | None = row["tool_pins"]  # D-EM: tool name -> `tool_pin`; None = not adopted yet
        self.failing = False  # a failure was reported and no success came since: said once per run of failures
        self._task: asyncio.Task | None = None
        self._again: asyncio.Task | None = None  # its start in the background (`restart`)
        self._ready: asyncio.Future | None = None
        self.started = 0.0  # when, on the monotonic clock
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

    def start(self) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        self._ready, self._stop, self.started = loop.create_future(), asyncio.Event(), time.monotonic()
        self._task = asyncio.create_task(self._main(self._ready, self._stop))
        return self._ready

    async def ensure(self) -> Client:
        """The live client; a server that stopped is started again."""
        async with self._lock:
            if self.client is None:
                if not self._stop.is_set():
                    raise RuntimeError("it is still starting")
                if self._task:
                    await asyncio.gather(self._task, return_exceptions=True)
                if not self.gone:  # one the owner ended is never started again
                    await self.start()
            if self.client is None:  # the start failed; `_main` reported it
                raise RuntimeError("it did not start")
            return self.client

    def restart(self) -> None:
        """Starts one that is down again as its next call would, but nothing waits for it."""

        async def again() -> None:
            with contextlib.suppress(RuntimeError):  # it did not start: `_main` reported it
                await self.ensure()

        if (
            self.client is None
            and self._stop.is_set()
            and not self.gone
            and (self._again is None or self._again.done())
        ):
            self._again = asyncio.create_task(again())

    async def _main(self, ready: asyncio.Future, stop: asyncio.Event) -> None:
        try:
            if self.after:
                await asyncio.wait([self.after], timeout=MCP_CLOSE_WAIT_SECONDS)
            async with contextlib.AsyncExitStack() as stack:
                client = await connect(stack, self.row, self._on_message)
                await self._relist(client)
                self.client, self.was_up = client, True
                self.failing = False
                if not ready.done():
                    ready.set_result(None)
                self.owner.changed()
                await stop.wait()
        except Exception as e:  # noqa: BLE001 - the server's failure is reported, never raised into the agent
            if self.gone:  # the owner ended it: nothing to report, but not to lose either
                log.warning("MCP server %s failed while it closed: %s", self.name, why(e))
            await self.failed(f"could not start: {why(e)}")
        finally:
            self.client = None
            stop.set()  # whatever ended it, the next call starts it again
            if not ready.done():
                ready.set_result(None)

    async def _on_message(self, message) -> None:
        if isinstance(message, ToolListChangedNotification) and self.client:
            try:
                await self._relist(self.client)
                self.owner.changed()
            except Exception:  # the old list stays
                log.exception("listing the tools of MCP server %s again failed", self.name)

    async def _relist(self, client: Client) -> None:
        tools, cursor = [], None
        while True:
            page = await client.list_tools(cursor=cursor, cache_mode="refresh")
            tools += page.tools
            cursor = page.next_cursor
            if not cursor:
                break
        self.raw = tools
        if self.pins is None:  # a server in use before pins existed: trust on first use (owner decision Q1)
            await self._adopt()
        await self._report_withheld()

    async def _adopt(self) -> None:
        """Pins every listed tool, only while the row has no pins: a pin on the Connections page or another process's
        adoption that came first wins, and its pins are read back."""
        db, pins = self.owner.db, {t.name: tool_pin(t) for t in self.raw}
        rows = await db.update("mcp_servers", {"tool_pins": pins}, is_null=("tool_pins",), name=self.name)
        rows = rows or await db.select("mcp_servers", name=self.name)
        self.pins = rows[0]["tool_pins"] if rows else {}

    def usable(self, tool: Tool) -> bool:
        """D-EM: the tool's definition is the one the owner pinned."""
        pin = (self.pins or {}).get(tool.name)
        return pin is not None and pin["hash"] == tool_hash(tool)

    async def _report_withheld(self) -> None:
        """Each withheld tool once per (server, tool, definition) in this process, to the superior (D-R, D-GH)."""
        for tool in self.raw:
            key = (self.name, tool.name, tool_hash(tool))
            if self.usable(tool) or key in self.owner.reported:
                continue
            name = printable(f"{self.name}.{tool.name}", newlines=False)
            await self.owner.report(
                f"MCP tool `{name}` is new or changed and is withheld; test and accept it on the Connections page."
            )
            self.owner.reported.add(key)

    async def failed(self, what: str) -> None:
        if self.failing or self.gone:
            return
        self.failing = True
        await self.owner.report(f"MCP server {self.name} {what}.")

    async def call(self, tool: str, args: dict) -> ToolResult:
        head, text, failed = await self._raw_call(tool, args)
        body = fenced(f"mcp.{self.name}", text)
        if not failed:
            return ToolResult(body)
        # the server's words (an error message) are data from outside Clark: fenced like its output (D-AG)
        return failure(f"Tool failed: {head}.\n{body}" if head else f"Tool failed: {body}", "mcp_error")

    async def _raw_call(self, tool: str, args: dict, again: bool = True) -> tuple[str, str, bool]:
        """(head, text, failed): the result text unfenced; `head` says what failed when the call itself did. `again`: a
        call whose HTTP session the server had dropped (it restarted) was not run, so it is made once more in a new
        one."""
        try:
            client = await self.ensure()
        except Exception as e:  # noqa: BLE001 - still starting, or the start failed (reported by `_main`)
            if self.gone:
                return self._ended("the call was not made")
            return f"MCP server {self.name} is not running", why(e), True
        if self.gone:  # ended while this call waited for it
            return self._ended("the call was not made")
        listed = next((t for t in self.raw if t.name == tool), None)
        if listed is None or not self.usable(listed):  # D-EM: the one path of model, approved and monitor calls
            where = printable(f"{self.name}.{tool}", newlines=False)
            return (
                f"MCP tool {where} is not accepted",
                "its definition is new or changed since the owner accepted it (accept it again on the Connections page)",
                True,
            )
        call = asyncio.ensure_future(client.call_tool(tool, args))
        self._calls.add(call)
        try:
            result = await call
        except asyncio.CancelledError:
            if self.gone is None or asyncio.current_task().cancelling():  # type: ignore[union-attr]
                raise  # the run was cancelled, not the server
            return self._ended("whether the call took effect is not known")
        except MCPError as e:
            if again and (e.error.code, e.error.message) == SESSION_OVER:
                self._down(client)
                return await self._raw_call(tool, args, again=False)
            if e.error.code != CONNECTION_CLOSED:  # the server answered with an error: it is up, the call failed
                return f"MCP server {self.name} refused the call", why(e), True
            return await self._died(client, e)
        except Exception as e:  # noqa: BLE001 - a closed stream, a transport error: the session is gone
            return await self._died(client, e)
        finally:
            self._calls.discard(call)
        self.failing = False
        return "", _text(result), bool(result.is_error)

    def _ended(self, text: str) -> tuple[str, str, bool]:
        return f"MCP server {self.name} was {self.gone} by the owner", text, True

    async def _died(self, client: Client, e: BaseException) -> tuple[str, str, bool]:
        if self.gone:  # its closing broke the call
            return self._ended("whether the call took effect is not known")
        if self._down(client):
            await self.failed(f"stopped answering: {why(e)}")
        head = f"MCP server {self.name} stopped answering; it is started again at the next call"
        return head, why(e), True

    def _down(self, client: Client) -> bool:
        """The session is gone. A late failure of an older one must not stop the one just started: False then."""
        if self.client is not client:
            return False
        self._stop.set()  # whatever is left of the session ends; the next call starts it again
        self.client = None
        return True

    async def refresh(self) -> None:
        """`McpServers.refresh` for this server."""
        self.restart()
        if (client := self.client) is None:
            return
        before = [t.model_dump_json() for t in self.raw]
        try:
            async with asyncio.timeout(MCP_START_SECONDS):
                await self._relist(client)
        except Exception as e:  # the old list stays
            if isinstance(e, MCPError) and (
                e.error.code == CONNECTION_CLOSED or (e.error.code, e.error.message) == SESSION_OVER
            ):
                log.warning("MCP server %s ended since its last call; it is started again", self.name)
                self._down(client)
                self.restart()  # now, so that the run's first call does not fail on the dead one
            else:
                log.exception("listing the tools of MCP server %s again failed", self.name)
        if before != [t.model_dump_json() for t in self.raw]:
            self.owner.changed()

    def remove(self, reason: str) -> asyncio.Task:
        """The owner removed, turned off or changed it: its calls fail with that at once. The task is its end."""
        self.gone = reason
        for call in self._calls:
            call.cancel()
        return asyncio.create_task(self._end())

    async def _end(self) -> None:
        await self.close()
        if self.after:  # the one it replaced may still be closing: the next one waits for both
            await asyncio.wait([self.after])

    async def close(self) -> None:
        self._stop.set()
        if self._again:
            self._again.cancel()  # it must not start one that is being closed
            await asyncio.gather(self._again, return_exceptions=True)
        if self._task:
            if self.client is None:  # still starting (or never answering): nothing waits on `stop` yet
                self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._ready and not self._ready.done():  # cancelled before it first ran: `_main` never answered
            self._ready.set_result(None)


def cause(e: BaseException) -> BaseException:
    """The SDK's task groups wrap what went wrong in groups; the first one inside says it."""
    while isinstance(e, BaseExceptionGroup):
        e = e.exceptions[0]
    return e


def why(e: BaseException) -> str:
    """The reason in one line. A sign-in error is already in safe words (`_Provider`)."""
    e = cause(e)
    return printable(f"{type(e).__name__}: {e}", newlines=False)[:300]


class McpServers:
    def __init__(self, db: Db, report: Callable[[str], Awaitable[None]], names: list[str]):
        self.db, self.report = db, report
        self._names = names  # the Agent's `permissions.mcp`
        self._lock = asyncio.Lock()  # one reconcile at a time
        self.version = 0  # grows whenever a tool list changes: a conversation reads `tools()` again
        self.reported: set[tuple[str, str, str]] = set()  # withheld (server, tool, hash) already reported
        self._servers: list[_Server] = []
        self._closing: dict[str, asyncio.Task] = {}  # name -> the end of the server last removed under it
        self._why: dict[str, str] = {}  # name -> "removed" or "turned off": the Agent's servers that do not run
        self._starting: list[asyncio.Future] = []

    @classmethod
    async def open(cls, db: Db, agent_row: dict, report: Callable[[str], Awaitable[None]]) -> "McpServers":
        self = cls(db, report, list(dict.fromkeys(allowed_mcp(agent_row))))
        rows = await self._rows()
        # Not a report to Core: nothing is wrong with the run, and a call to such a server says why (`_why`). A server
        # the owner turned off is their own doing and comes back without a re-grant, so it is not a warning; a name with
        # no row at all should be impossible (`mcp_server_forgotten` takes it out with the row), so that one is.
        if gone := [n for n in self._names if n not in rows]:
            log.warning("MCP servers in permissions.mcp with no mcp_servers row, skipped: %s", ", ".join(gone))
        if off := [n for n in self._names if n in rows and not rows[n]["enabled"]]:
            log.info("MCP servers in permissions.mcp turned off, skipped: %s", ", ".join(off))
        self._apply(rows)  # nothing waits for a start here: the executor's watchers go first
        return self

    async def _rows(self) -> dict[str, dict]:
        """The servers' rows, each with whether the owner shares it. `shared` is no column: the Connections page's test
        and `mcp-host` itself read the row alone, and so start the server."""
        rows, shared = await asyncio.gather(
            self.db.select("mcp_servers", in_={"name": self._names}), shared_mcp.names(self.db)
        )
        return {r["name"]: {**r, "shared": r["transport"] == "stdio" and r["name"] in shared} for r in rows}

    async def reconcile(self) -> None:
        """The servers as `mcp_servers` has them now: one that was removed, turned off or changed ends at once, a
        new or changed one starts, and a new pin takes effect."""
        async with self._lock:
            self._apply(await self._rows())

    def _apply(self, rows: dict[str, dict]) -> None:
        stay, gone, moved = [], [], False
        for s in self._servers:
            row = rows.get(s.name)
            pins = row and row["tool_pins"]  # None: this read is older than the server's own adoption
            if row is None:
                gone.append((s, "removed"))
            elif not row["enabled"]:
                gone.append((s, "turned off"))
            # changed, or down and since pinned: it starts again, and a run waits for it. (A sign-in alone changes no
            # row: `refresh` tries that one.) A keyring that cannot be read changes nothing.
            elif (_config(row) not in (None, s.config)) or (s._stop.is_set() and pins is not None and pins != s.pins):
                gone.append((s, "changed"))
            else:
                if pins is not None and pins != s.pins:
                    s.pins, moved = pins, True
                stay.append(s)
        held = {s.name for s in stay}
        new = [_Server(self, rows[n]) for n in self._names if n in rows and rows[n]["enabled"] and n not in held]
        self._servers = sorted(stay + new, key=lambda s: self._names.index(s.name))
        for server, reason in gone:
            self._closing[server.name] = server.remove(reason)
        for server in new:
            server.after = self._closing.get(server.name)
        self._why = {
            n: "turned off" if n in rows else "removed" for n in self._names if not (n in rows and rows[n]["enabled"])
        }
        self._starting += [s.start() for s in new]
        if gone or new or moved:
            self.changed()

    async def wait_started(self) -> None:
        """Once, before a run's first turn: waits up to MCP_START_SECONDS for the servers. A slower one keeps starting;
        its tools appear when it is ready (`version`). Later calls return at once."""
        starting, self._starting = self._starting, []
        if starting:
            await asyncio.wait(starting, timeout=MCP_START_SECONDS)

    async def starting(self, name: str) -> bool:
        """For an approved call of the tool `name` (`mcp_tool_name`) that is not listed: whether its server is still
        coming up, after waiting for that up to MCP_START_SECONDS. False past MCP_APPROVED_SECONDS: it hangs."""
        for s in self._servers:
            if (
                s._ready is None
                or s._ready.done()
                or not name.startswith(re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp__{s.name}__"))
            ):
                continue
            if time.monotonic() - s.started < MCP_APPROVED_SECONDS:
                await asyncio.wait([s._ready], timeout=MCP_START_SECONDS)
                return True
        return False

    async def refresh(self) -> None:
        """At a run's start: reconciles, and lists the tools of every live server again: a `list_changed` that never
        arrived (an HTTP stream the SDK gave up on) is picked up here, and so is a server that started late. One that is
        down starts again, and no run waits for it: without tools, no call of the model would start it."""
        await self.reconcile()
        # together: a slow one adds only its own time
        await asyncio.gather(*(server.refresh() for server in self._servers))

    def changed(self) -> None:
        self.version += 1

    @property
    def configured(self) -> bool:
        """The Agent may use MCP servers; one of them may still be missing or off."""
        return bool(self._names)

    async def call(self, server: str, tool: str, args: dict) -> tuple[str, bool] | None:
        """A monitor's call: the unfenced result text and whether it failed (the caller fences what it shows). None:
        the owner changed the server and it is not back yet, so there is nothing to report, for as long as a start
        takes."""
        found = next((s for s in self._servers if s.name == server), None)
        if found is None:
            if server in self._why:
                return f"MCP server {server} was {self._why[server]} by the owner", True
            return f"MCP server {printable(server, newlines=False)} is not running in this Agent.", True
        starting = found.after and not found.was_up and found.client is None and not found._stop.is_set()
        if starting and time.monotonic() - found.started < MCP_CLOSE_WAIT_SECONDS + MCP_START_SECONDS:
            return None  # it replaces a changed one
        head, text, failed = await found._raw_call(tool, args)
        if failed and found.gone:  # ended during the call
            return None if found.gone == "changed" else (f"MCP server {server} was {found.gone} by the owner", True)
        return (f"{head}: {text}" if head else text), failed

    def read_only(self, server: str, tool: str) -> bool:
        """The tool's `readOnlyHint`; False when the tool is unknown."""
        for s in self._servers:
            for t in s.raw:
                if s.name == server and t.name == tool:
                    return bool(t.annotations and t.annotations.read_only_hint)
        return False

    def tools(self) -> list[ToolSpec]:
        specs, seen = [], set()
        for server in self._servers:
            for tool in server.raw:
                if not server.usable(tool):  # D-EM: the model never sees a tool the owner has not pinned
                    continue
                name = mcp_tool_name(server.name, tool.name)
                if name in seen:  # two tools whose names differ only in characters the providers refuse
                    log.warning("MCP tool %s.%s has the same SDK-safe name as another; skipped", server.name, tool.name)
                    continue
                seen.add(name)
                hint = tool.annotations.read_only_hint if tool.annotations else None
                specs.append(
                    ToolSpec(
                        name,
                        printable(tool.description or tool.title or tool.name),
                        tool.input_schema,
                        _handler(server, tool.name),
                        effect=not hint,
                        permission=f"mcp.{server.name}.{tool.name}",
                    )
                )
        return specs

    async def aclose(self) -> None:
        await asyncio.gather(*self._closing.values(), *(s.close() for s in self._servers), return_exceptions=True)


def _handler(server: _Server, tool: str) -> Callable[[dict], Awaitable[ToolResult]]:
    return lambda args: server.call(tool, args)
