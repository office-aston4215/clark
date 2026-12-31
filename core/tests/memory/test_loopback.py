"""The loopback app in-process (httpx over ASGI) against the real tables (marker db): temporary Agents with each
memory permission, a test key in place of keyring's, fake models. Every test removes what it made."""

import uuid

import httpx
import pytest

from clark.memory.server import app as server

pytestmark = pytest.mark.db
KEY = "test-loopback-key"


@pytest.fixture
async def http(db, monkeypatch, fake_models):
    monkeypatch.setattr(server, "loopback_key", lambda: KEY)
    app = server.loopback_app(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:56336") as client:
        yield client


@pytest.fixture
async def agents(db):
    """slug of a temporary Agent per memory level (None: no `memory` key)."""
    made = {}
    for level in ("none", "read", "write", None):
        permissions = {} if level is None else {"memory": level}
        row = await db.insert(
            "agents", {"slug": f"t-mem-{uuid.uuid4().hex[:8]}", "name": "test", "permissions": permissions}
        )
        made[level] = row
    yield {level: row["slug"] for level, row in made.items()}
    for row in made.values():
        await db.delete("agents", id=row["id"])


async def post(http, caller, tool, args, key=KEY) -> httpx.Response:
    headers = {"X-Clark-Key": key} if key is not None else {}
    return await http.post("/call", headers=headers, json={"caller": caller, "tool": tool, "args": args})


async def test_loopback_refusals(db, http, agents):
    content = f"zq{uuid.uuid4().hex[:12]} must not be written"
    write = {"content": content, "epistemic_status": "inference", "category": "work"}
    for key in (None, "", "wrong-key"):
        r = await post(http, "owner", "memory_write", write, key=key)
        assert r.status_code == 403 and "result" not in r.json()
    r = await post(http, f"agent:{agents['none']}", "memory_search", {"query": content})
    assert r.json() == {"error": f"memory is off for agent:{agents['none']}"}
    r = await post(http, f"agent:{agents['read']}", "memory_write", write)
    assert r.json() == {"error": f"memory write is not granted to agent:{agents['read']}"}
    assert (
        "results" in (await post(http, f"agent:{agents['read']}", "memory_search", {"query": content})).json()["result"]
    )
    assert (await post(http, "agent:t-no-such-agent", "memory_write", write)).json() == {
        "error": "unknown agent agent:t-no-such-agent"
    }
    assert (await post(http, "client:x", "memory_write", write)).json() == {
        "error": "caller must be owner or agent:<slug>"
    }
    assert (
        (await post(http, "owner", "memory_write", {"text": "x"}))
        .json()["error"]
        .startswith("invalid arguments for memory_write")
    )
    assert await db.select("memories", content=content) == []


async def test_write_agents_and_the_owner_write(db, http, agents):
    ids = []
    try:
        for caller in (f"agent:{agents['write']}", f"agent:{agents[None]}", "owner"):
            content = f"zq{uuid.uuid4().hex[:12]} written by {caller}"
            args = {"content": content, "epistemic_status": "inference"}
            if caller != "owner":  # an Agent says what it is about; the app may leave it to the extractor
                refused = (await post(http, caller, "memory_write", args)).json()["error"]
                assert "'category' is a required property" in refused
                args["category"] = "work"
            r = await post(http, caller, "memory_write", args)
            ids.append(r.json()["result"]["id"])
            got = (await post(http, caller, "memory_get", {"id": ids[-1]})).json()["result"]
            assert (got["writer"], got["content"]) == (caller, content)
    finally:
        for id_ in ids:
            await db.rpc("memory_delete", p_id=id_)


async def test_loopback_not_limited(db, http):
    before = await db.select("audit_log", action="mem.call")
    for _ in range(
        70
    ):  # the external rate (60 a minute) does not apply on loopback, and loopback writes no mem.call row
        r = await post(http, "owner", "memory_conflicts", {})
        assert "result" in r.json()
    assert len(await db.select("audit_log", action="mem.call")) == len(before)


async def test_confirm_is_for_the_owner_and_core_only(db, http, agents):
    core = await db.core()
    args = {"id": str(uuid.uuid4()), "message_id": str(uuid.uuid4())}
    r = await post(http, f"agent:{agents['write']}", "memory_confirm", args)
    assert r.json() == {"error": f"memory confirm is not granted to agent:{agents['write']}"}
    r = await post(http, f"agent:{core['slug']}", "memory_confirm", args)  # granted: the SQL answers
    assert r.json() == {"error": f"message {args['message_id']} is not the owner's"}
    r = await post(http, "owner", "memory_confirm", {"id": args["id"]})  # the owner's own Confirm sends no message
    assert r.json() == {"error": f"memory {args['id']} is not an active or contested memory"}
