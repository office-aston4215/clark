import json
import subprocess
import sys
import uuid
from types import SimpleNamespace

import jwt
import pytest
from postgrest.exceptions import APIError

from clark.common.config import Config
from clark.kernel import db as db_module
from clark.kernel.db import PAGE_ROWS, TOKEN_ENV, Db, role_token


class _Query:
    """Records each executed request; returns `pages` one per request."""

    def __init__(self, client):
        self.client = client

    def __getattr__(self, name):  # select, eq, is_, gt, in_, order, range: all chain
        return lambda *a, **k: self

    async def execute(self):
        self.client.requests += 1
        return SimpleNamespace(data=self.client.pages.pop(0) if self.client.pages else [])


class _Client:
    def __init__(self, *pages):
        self.pages, self.requests = list(pages), 0

    def table(self, name):
        return _Query(self)

    def rpc(self, name, args):
        return _Query(self)


async def test_select_one_request_for_short_page():
    client = _Client([{"id": 1}, {"id": 2}])
    assert await Db(client).select("agents") == [{"id": 1}, {"id": 2}]
    assert client.requests == 1


async def test_one_refuses_multiple_rows():
    with pytest.raises(ValueError, match="at most one"):
        await Db(_Client([{"id": 1}, {"id": 2}])).one("agents", slug="core")


async def test_setting_cache_returns_independent_values():
    client = _Client([{"value": {"items": []}}])
    db = Db(client)
    first = await db.setting("example")
    first["items"].append("changed")
    assert await db.setting("example") == {"items": []}
    assert client.requests == 1


async def test_keyset_scan_uses_last_key(monkeypatch):
    from clark.kernel import db as module

    monkeypatch.setattr(module, "PAGE_ROWS", 2)
    seen = []

    class Query(_Query):
        def gt(self, key, value):
            seen.append((key, value))
            return self

    client = _Client([{"id": 1}, {"id": 3}], [{"id": 5}])
    client.table = lambda name: Query(client)
    assert [r["id"] async for r in Db(client).scan("events")] == [1, 3, 5]
    assert seen == [("id", 3)]


@pytest.mark.parametrize(
    ("table", "order", "by"),
    [
        ("tasks", "created_at", ["created_at", "id"]),
        ("tasks", "id", ["id"]),
        ("tasks", None, ["id"]),
        ("heartbeats", "id", ["id", "kind"]),
    ],
)
async def test_select_ends_its_order_with_the_primary_key(table, order, by):
    """Pages are cut by offset: rows with equal `order` values must not change places between two pages."""
    seen = []

    class Query(_Query):
        def order(self, column):
            seen.append(column)
            return self

    client = _Client()
    client.table = lambda name: Query(client)
    await Db(client).select(table, order=order)
    assert seen == by


async def test_select_reads_on_after_a_full_page():
    full = [{"id": i} for i in range(PAGE_ROWS)]
    client = _Client(full, [{"id": "last"}])
    assert len(await Db(client).select("agents")) == PAGE_ROWS + 1
    assert client.requests == 2


@pytest.mark.db
async def test_insert_new_once(db):
    slug = f"t-dedup-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    try:
        row = {"agent_id": agent["id"], "source": "t", "body": "b", "dedup_key": f"k-{slug}"}
        first = await db.insert_new("events", row, "dedup_key")
        assert first and first["dedup_key"] == row["dedup_key"]
        assert await db.insert_new("events", row, "dedup_key") is None
        assert len(await db.select("events", agent_id=agent["id"])) == 1
    finally:
        await db.delete("agents", id=agent["id"])


async def test_rpc_rows_reads_on_after_a_full_page():
    """A set-returning function is paged like a table: PostgREST cuts each answer at max_rows."""
    full = [{"id": i} for i in range(PAGE_ROWS)]
    client = _Client(full, full, [{"id": "last"}])
    assert len(await Db(client).rpc_rows("memory_search", p={})) == 2 * PAGE_ROWS + 1
    assert client.requests == 3


async def test_a_process_uses_the_key_the_supervisor_gave_it(monkeypatch):
    keys = []

    async def client(url, key, options):
        keys.append(key)

    monkeypatch.setattr(db_module, "acreate_client", client)
    local = Config("local", "http://127.0.0.1:1", "", "service", "")
    hosted = Config("hosted", "https://x.supabase.co", "", "service", "")
    await Db.connect(local)
    monkeypatch.setattr(db_module, "_token", "own")
    await Db.connect(local)
    await Db.connect(hosted)  # signed with the Local stack's secret: nothing there accepts it
    assert keys == ["service", "own", "service"]


def test_no_child_inherits_the_process_key():
    """An Agent's shell is a child of its process."""
    look = f"import os; print({TOKEN_ENV!r} in os.environ)"
    code = (
        "import json, os, subprocess, sys; from clark.kernel import db; "
        f"child = subprocess.check_output([sys.executable, '-c', {look!r}]); "
        "print(json.dumps([db._token, child.decode().strip()]))"
    )
    env = {**db_module.os.environ, TOKEN_ENV: "own"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["own", "False"]


def test_a_role_token_names_its_role():
    secret = "s" * 40
    assert jwt.decode(role_token("clark_agent", secret), secret, ["HS256"])["role"] == "clark_agent"


BAD = "a\x00b\ud800c 한글"
GOOD = "ab?c 한글"


async def test_every_write_drops_what_postgres_refuses():
    """A NUL or a lone surrogate in outside text (a mail, a file, a tool result) must not fail the write."""
    sent = []

    class Query(_Query):
        def __getattr__(self, name):
            def step(*args, **_):
                sent.append((name, args[0] if args else None))
                return self

            return step

    client = _Client([{}], [{}], [{}], [{}], [{}], [{}])
    client.table = lambda name: Query(client)
    client.rpc = lambda name, args: sent.append(("rpc", args)) or Query(client)
    db = Db(client)
    row, clean = (
        {BAD: [BAD, {"n": 1.5, "x": None}], "ok": "plain"},
        {GOOD: [GOOD, {"n": 1.5, "x": None}], "ok": "plain"},
    )
    await db.insert("events", row)
    await db.upsert("events", [row])
    await db.insert_new("events", row, "dedup_key")
    await db.update("events", row, id=1)
    await db.rpc("f", p=row)
    await db.rpc_rows("f", p=row)
    given = [value for name, value in sent if name in ("insert", "upsert", "update", "rpc")]
    assert given == [clean, [clean], clean, clean, {"p": clean}, {"p": clean}]
    assert row["ok"] == "plain" and BAD in row  # the caller's own value is untouched


@pytest.mark.db
async def test_postgres_takes_outside_text_with_a_nul(db):
    slug = f"t-nul-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    try:
        row = {"agent_id": agent["id"], "source": "t", "body": BAD, "payload": {"k": BAD}, "dedup_key": f"k-{slug}"}
        for part in ({"body": "a\x00b", "payload": {}}, {"body": "b", "payload": {"k": "a\x00b"}}):
            with pytest.raises(APIError):  # why the rule is there: neither text nor jsonb holds a NUL
                await db.client.table("events").insert({**row, **part}).execute()
        event = await db.insert_new("events", row, "dedup_key")
        assert (event["body"], event["payload"]) == (GOOD, {"k": GOOD})
        (event,) = await db.update("events", {"payload": {BAD: 1}}, id=event["id"])
        assert event["payload"] == {GOOD: 1}
    finally:
        await db.delete("agents", id=agent["id"])
