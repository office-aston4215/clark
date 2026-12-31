"""The MCP app in-process (httpx over ASGI, lifespan run), against the real tables (marker db). The hosted project
is a test ES256 key, as in the device-link tests; the shared `devices.auth` setting is never written (the
verifier's `owner()` is replaced). Fake models; every test deletes what it wrote."""

import asyncio
import json
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from clark.common import hosted
from clark.memory.server import app as server
from clark.memory.server import tools

pytestmark = pytest.mark.db
URL = "https://example.supabase.co"
OWNER = str(uuid.uuid4())
KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())
METADATA_URL = "https://aston4215.com/.well-known/oauth-protected-resource/projects/clark/clark-mem"
PROTOCOL = "2025-06-18"


class FakeJwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": KEY.public_key()})()


CLIENT = str(uuid.uuid4())  # granted by the `http` fixture
UNGRANTED = str(uuid.uuid4())


def token(*, key=KEY, sub=OWNER, aal="aal1", exp=3600, client_id=CLIENT) -> str:
    """An OAuth client token as Supabase issues them: aal1 whatever the consent's sign-in was."""
    claims = {"sub": sub, "aud": "authenticated", "aal": aal, "exp": int(time.time()) + exp}
    if client_id:
        claims["client_id"] = client_id
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": "k1"})


def owner_session(**kw) -> str:
    """The owner's own sign-in on the consent page: aal2, no client_id."""
    return token(aal=kw.pop("aal", "aal2"), client_id=kw.pop("client_id", None), **kw)


@pytest.fixture
async def http(db, monkeypatch, fake_models):
    async def owner(self):
        return OWNER

    monkeypatch.setattr(server.HostedVerifier, "owner", owner)
    await db.insert("mem_clients", {"client_id": CLIENT, "client_name": "Test client"})
    clock, rate = [0.0], [60]  # a frozen clock: no refill unless a test moves it; the shared setting is never written

    async def rate_of() -> int:
        return rate[0]

    app = server.mcp_app(
        db,
        URL,
        verifier=hosted.Verifier(URL, jwks=FakeJwks()),
        limiter=server.RateLimiter(rate_of, now=lambda: clock[0]),
    )
    started, stop = asyncio.Event(), asyncio.Event()

    async def lifespan():  # one task enters and leaves it: the fixture's setup and teardown run in different tasks
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(lifespan())
    await asyncio.wait_for(started.wait(), 20)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:56335", timeout=120
    ) as client:
        client.clock, client.rate = clock, rate  # type: ignore[attr-defined]
        yield client
    stop.set()
    await task
    await db.delete("mem_clients", client_id=CLIENT)


async def rpc(http, method: str, params: dict, bearer: str, id_: int = 1) -> httpx.Response:
    return await http.post(
        "/mem",
        json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params},
        headers={
            "Authorization": f"Bearer {bearer}",
            "MCP-Protocol-Version": PROTOCOL,
            "Accept": "application/json, text/event-stream",
        },
    )


async def call(http, name: str, args: dict, bearer: str | None = None) -> dict:
    r = await rpc(http, "tools/call", {"name": name, "arguments": args}, bearer or token())
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


async def test_refused_tokens(db, http):
    content = f"zq{uuid.uuid4().hex[:12]} must not be written"
    for bad in (
        token(sub=str(uuid.uuid4())),
        token(client_id=None),
        token(exp=-60),
        token(key=OTHER_KEY),
        token(client_id=UNGRANTED),
        owner_session(),
        "not-a-jwt",
    ):
        r = await rpc(
            http,
            "tools/call",
            {"name": "memory_write", "arguments": {"content": content, "epistemic_status": "inference"}},
            bad,
        )
        assert r.status_code == 401
        assert f'resource_metadata="{METADATA_URL}"' in r.headers["www-authenticate"]
    r = await http.post("/mem", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert await db.select("memories", content=content) == []


async def test_unreachable_key_set_refuses_the_token(db, monkeypatch):
    class Down:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("down")

    async def owner(self):
        return OWNER

    monkeypatch.setattr(server.HostedVerifier, "owner", owner)
    assert await server.HostedVerifier(db, hosted.Verifier(URL, jwks=Down())).verify_token(token()) is None


async def test_a_bad_token_is_refused_before_the_database_is_read(db, monkeypatch):
    async def owner(self):
        raise AssertionError("the owner setting was read for a token that was refused anyway")

    monkeypatch.setattr(server.HostedVerifier, "owner", owner)
    verifier = server.HostedVerifier(db, hosted.Verifier(URL, jwks=FakeJwks()))
    assert await verifier.verify_token("not-a-jwt") is None
    assert await verifier.verify_token(token(exp=-60)) is None


async def grant(http, body: dict, bearer: str | None) -> httpx.Response:
    headers = {"Origin": server.CONSENT_ORIGIN} | ({"Authorization": f"Bearer {bearer}"} if bearer else {})
    return await http.post(server.GRANTS_PATH, json=body, headers=headers)


async def test_the_owners_aal2_session_grants_a_client(db, http):
    body = {"client_id": UNGRANTED, "client_name": "Claude\x1b[2J"}
    for bad in (None, owner_session(aal="aal1"), token(aal="aal2"), owner_session(sub=str(uuid.uuid4()))):
        r = await grant(http, body, bad)
        assert r.status_code == 403 and r.headers["access-control-allow-origin"] == server.CONSENT_ORIGIN
    assert (await grant(http, {"client_id": "../x"}, owner_session())).status_code == 400
    assert await db.select("mem_clients", client_id=UNGRANTED) == []
    try:
        for _ in range(2):  # a second consent of the same client keeps its one row
            r = await grant(http, body, owner_session())
            assert r.status_code == 200 and r.json() == {"granted": UNGRANTED}
        (row,) = await db.select("mem_clients", client_id=UNGRANTED)
        assert row["client_name"].startswith("Claude") and "\x1b" not in row["client_name"]
        r = await rpc(http, "tools/list", {}, token(client_id=UNGRANTED))
        assert r.status_code == 200
        await db.delete("mem_clients", client_id=UNGRANTED)  # revoking is deleting the row
        assert (await rpc(http, "tools/list", {}, token(client_id=UNGRANTED))).status_code == 401
    finally:
        await db.delete("mem_clients", client_id=UNGRANTED)


async def test_grants_preflight_allows_only_the_consent_site(http):
    r = await http.options(
        server.GRANTS_PATH,
        headers={
            "Origin": server.CONSENT_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == server.CONSENT_ORIGIN
    assert "authorization" in r.headers["access-control-allow-headers"]


async def test_metadata_served_under_mem(http):
    for path in (server.METADATA_PATH, "/.well-known/oauth-protected-resource/projects/clark/clark-mem"):
        r = await http.get(path)
        assert r.status_code == 200
        body = r.json()
        assert body["resource"] == server.RESOURCE_URL
        assert body["authorization_servers"] == [f"{URL}/auth/v1"]


async def test_owner_client_lists_and_calls_tools(db, http):
    r = await rpc(
        http,
        "initialize",
        {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        token(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "clark-mem"
    r = await rpc(http, "tools/list", {}, token(), 2)
    listed = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(listed) == set(tools.TOOLS) - {"memory_confirm"}  # Core's and the owner's only (D-ER)
    assert listed["memory_write"]["inputSchema"]["required"] == ["content", "epistemic_status"]
    tok = f"zq{uuid.uuid4().hex[:12]}"
    written = await call(
        http, "memory_write", {"content": f"{tok} is the owner's test word.", "epistemic_status": "owner_statement"}
    )
    try:
        found = await call(http, "memory_search", {"query": tok})
        assert written["id"] in [r["id"] for r in found["results"]]
        got = await call(http, "memory_get", {"id": written["id"]})
        assert (got["writer"], got["epistemic_status"]) == (f"client:{CLIENT}", "inference")
        r = await rpc(
            http,
            "tools/call",
            {"name": "memory_write", "arguments": {"content": tok, "epistemic_status": "confirmed_fact"}},
            token(),
        )
        assert r.json()["result"]["isError"] is True
        assert "Only the owner writes confirmed_fact" in r.json()["result"]["content"][0]["text"]
    finally:
        await db.rpc("memory_delete", p_id=written["id"])


async def test_large_body_accepted(db, http):
    text = ("Clark keeps every word of a long document. " * 130_000)[: 5 * 1024 * 1024]
    out = await call(http, "document_write", {"title": "large", "text": text})
    try:
        assert len(out["memories"]) == len(tools.chunk(text))
    finally:
        await db.rpc("memory_delete", p_id=out["id"])


async def raw_call(http, name: str, args: dict, bearer: str | None = None) -> dict:
    r = await rpc(http, "tools/call", {"name": name, "arguments": args}, bearer or token())
    assert r.status_code == 200, r.text
    return r.json()


async def test_client_without_delete_refused(db, http):
    written = await call(
        http, "memory_write", {"content": f"zq{uuid.uuid4().hex[:12]} keep me", "epistemic_status": "inference"}
    )
    try:
        out = await raw_call(http, "memory_delete", {"id": written["id"]})
        assert out["result"]["isError"] is True
        assert out["result"]["content"][0]["text"] == f"memory delete is not granted to client:{CLIENT}"
        assert await db.select("memories", id=written["id"])
        await db.update("mem_clients", {"rights": ["read", "write", "delete"]}, client_id=CLIENT)
        assert (await call(http, "memory_delete", {"id": written["id"]}))["deleted"]
    finally:
        await db.rpc("memory_delete", p_id=written["id"])


async def test_rights_read_per_request(db, http):
    args = {"content": f"zq{uuid.uuid4().hex[:12]} rights probe", "epistemic_status": "inference"}
    await db.update("mem_clients", {"rights": ["read"]}, client_id=CLIENT)
    out = await raw_call(http, "memory_write", args)
    assert out["result"]["isError"] is True and "memory write is not granted" in out["result"]["content"][0]["text"]
    assert await db.select("memories", content=args["content"]) == []
    await call(http, "memory_conflicts", {})  # read still granted
    await db.update("mem_clients", {"rights": ["read", "write"]}, client_id=CLIENT)  # no restart, same token
    written = await call(http, "memory_write", args)
    await db.rpc("memory_delete", p_id=written["id"])


async def test_rate_61st_call_gets_429_with_retry_after(db, http):
    for _ in range(60):
        await call(http, "memory_conflicts", {})
    out = await raw_call(http, "memory_conflicts", {})
    assert out["error"]["code"] == 429
    assert out["error"]["message"] == "Rate limit: 60 calls a minute"
    assert 0 < out["error"]["data"]["retry_after"] <= 1.0
    http.clock[0] += 1.0  # one token refilled
    await call(http, "memory_conflicts", {})


async def test_rate_refills():
    now = [0.0]

    async def rate_of() -> int:
        return 60

    limiter = server.RateLimiter(rate_of, now=lambda: now[0])
    assert [await limiter.take("a") for _ in range(60)] == [None] * 60
    assert await limiter.take("a") == pytest.approx(1.0)
    assert await limiter.take("b") is None  # another client has its own bucket
    now[0] = 0.5
    assert await limiter.take("a") == pytest.approx(0.5)
    now[0] = 1.0
    assert await limiter.take("a") is None
    now[0] = 1000.0  # a long pause refills to the capacity, not beyond
    assert [await limiter.take("a") for _ in range(60)] == [None] * 60
    assert await limiter.take("a") is not None


async def test_429_does_not_run_tool(db, http):
    http.rate[0] = 1
    first = {"content": f"zq{uuid.uuid4().hex[:12]} first", "epistemic_status": "inference"}
    second = {"content": f"zq{uuid.uuid4().hex[:12]} second", "epistemic_status": "inference"}
    written = await call(http, "memory_write", first)
    try:
        assert (await raw_call(http, "memory_write", second))["error"]["code"] == 429
        assert await db.select("memories", content=second["content"]) == []
    finally:
        await db.rpc("memory_delete", p_id=written["id"])


async def test_every_call_audited_no_content(db, http):
    word = f"zq{uuid.uuid4().hex[:12]}"
    before = {r["id"] for r in await db.select("audit_log", action="mem.call", target=CLIENT)}
    await call(http, "memory_search", {"query": word})
    await raw_call(http, "no_such_tool", {})
    await raw_call(http, "memory_delete", {"id": str(uuid.uuid4())})  # refused: delete not granted
    rows = [r for r in await db.select("audit_log", action="mem.call", target=CLIENT) if r["id"] not in before]
    assert sorted((r["details"]["name"], r["details"]["outcome"]) for r in rows) == [
        ("memory_delete", "refused"),
        ("memory_search", "ok"),
        ("no_such_tool", "refused"),
    ]
    for r in rows:
        assert set(r["details"]) == {"kind", "name", "outcome"} and r["details"]["kind"] == "tool"
        assert word not in json.dumps(r)


async def test_list_resources_and_templates(http):
    r = await rpc(http, "resources/list", {}, token())
    assert [x["uri"] for x in r.json()["result"]["resources"]] == ["memory://recent"]
    assert r.json()["result"]["resources"][0]["mimeType"] == "application/json"
    r = await rpc(http, "resources/templates/list", {}, token(), 2)
    assert [x["uriTemplate"] for x in r.json()["result"]["resourceTemplates"]] == [
        "memory://entity/{id}",
        "memory://document/{id}",
    ]


async def test_read_entity_resource(db, http):
    entity = (
        await db.client.table("entities").insert({"name": f"zq{uuid.uuid4().hex[:12]}", "type": "other"}).execute()
    ).data[0]
    try:
        r = await rpc(http, "resources/read", {"uri": f"memory://entity/{entity['id']}"}, token())
        (content,) = r.json()["result"]["contents"]
        assert content["mimeType"] == "application/json" and content["uri"] == f"memory://entity/{entity['id']}"
        assert json.loads(content["text"])["name"] == entity["name"]
    finally:
        await db.client.table("entities").delete().eq("id", entity["id"]).execute()


async def test_recent_resource_holds_the_newest_active_memories(db, http, monkeypatch):
    monkeypatch.setattr(tools, "RECENT_RESOURCE_ROWS", 2)
    tok, ids = f"zq{uuid.uuid4().hex[:12]}", []

    async def write(text: str, **extra) -> str:
        args = {"content": f"{tok} {text}", "epistemic_status": "inference", **extra}
        ids.append((await call(http, "memory_write", args))["id"])
        return ids[-1]

    try:
        await write("one row too many")
        kept, old = await write("still true"), await write("no longer true")
        new = await write("true instead", supersedes=old)
        ids.append((await call(http, "document_write", {"title": tok, "text": f"{tok} a document"}))["id"])
        r = await rpc(http, "resources/read", {"uri": "memory://recent"}, token())
        body = json.loads(r.json()["result"]["contents"][0]["text"])
        assert [m["id"] for m in body["memories"]] == [new, kept]  # not `old`, nor the document's chunk
        assert "memory_search" in body["note"]
    finally:
        for id_ in reversed(ids):
            await db.rpc("memory_delete", p_id=id_)


async def test_read_unknown_resource_is_error(http):
    for uri in ("memory://nothing", f"memory://entity/{uuid.uuid4()}", "memory://entity/"):
        out = (await rpc(http, "resources/read", {"uri": uri}, token())).json()
        assert out["error"]["code"] in (-32002, -32602), out


async def test_prompts_listed_and_filled(http):
    r = await rpc(http, "prompts/list", {}, token())
    assert [p["name"] for p in r.json()["result"]["prompts"]] == ["recall", "remember"]
    r = await rpc(http, "prompts/get", {"name": "recall", "arguments": {"topic": "the boiler"}}, token(), 2)
    text = r.json()["result"]["messages"][0]["content"]["text"]
    assert text.startswith("Search memory for the boiler with memory_search")
    r = await rpc(http, "prompts/get", {"name": "remember", "arguments": {"text": "x"}}, token(), 3)
    assert (
        "inference for your own conclusions and for what the owner told you"
        in r.json()["result"]["messages"][0]["content"]["text"]
    )
    assert "error" in (await rpc(http, "prompts/get", {"name": "recall", "arguments": {}}, token(), 4)).json()


async def test_resource_read_audited_and_limited(db, http):
    word = f"zq{uuid.uuid4().hex[:12]}"
    before = {r["id"] for r in await db.select("audit_log", action="mem.call", target=CLIENT)}
    await rpc(http, "resources/read", {"uri": "memory://recent"}, token())
    await rpc(http, "prompts/get", {"name": "recall", "arguments": {"topic": word}}, token(), 2)
    await db.update("mem_clients", {"rights": ["write"]}, client_id=CLIENT)
    denied = (await rpc(http, "resources/read", {"uri": "memory://recent"}, token(), 3)).json()
    assert "memory read is not granted" in denied["error"]["message"]
    rows = [r for r in await db.select("audit_log", action="mem.call", target=CLIENT) if r["id"] not in before]
    assert sorted((r["details"]["kind"], r["details"]["name"], r["details"]["outcome"]) for r in rows) == [
        ("prompt", "recall", "ok"),
        ("resource", "memory://recent", "ok"),
        ("resource", "memory://recent", "refused"),
    ]
    assert word not in json.dumps(rows)
    await db.update("mem_clients", {"rights": ["read"]}, client_id=CLIENT)
    http.rate[0] = 1
    assert "error" not in (await rpc(http, "resources/read", {"uri": "memory://recent"}, token(), 5)).json()
    out = (await rpc(http, "resources/read", {"uri": "memory://recent"}, token(), 6)).json()
    assert out["error"]["code"] == 429
