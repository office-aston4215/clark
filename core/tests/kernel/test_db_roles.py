"""The process roles through the real API (Kong, PostgREST, Realtime); their exact privileges are pgTAP's
(process_roles_test.sql)."""

import asyncio
import os
import uuid

import pytest
from postgrest.exceptions import APIError

from clark.common.config import Config
from clark.kernel import db as db_module
from clark.kernel.db import Db, role_token
from clark.kernel.live import joined, watch
from clark.mcp_host.server import McpHost

pytestmark = pytest.mark.db


@pytest.fixture
async def as_role(db, monkeypatch):
    """`await as_role(name)`: a Db as a process of that role gets it."""
    made = []

    async def connect(role: str) -> Db:
        monkeypatch.setattr(db_module, "_token", role_token(role, os.environ["CLARK_TEST_JWT_SECRET"]))
        made.append(await Db.connect(Config.load_test(), "test"))
        return made[-1]

    yield connect
    for d in made:
        await d.client.remove_all_channels()


async def test_mcp_host_reads_its_servers_and_nothing_else(as_role):
    host = await as_role("clark_mcp_host")
    assert await McpHost(host)._row("no-such-server") is None
    for refused in (host.select("agents"), host.select("api_keys"), host.rpc("setting_set", p_key="x", p_value=1)):
        with pytest.raises(APIError) as e:
            await refused
        assert e.value.code == "42501"


@pytest.mark.parametrize(
    ("role", "table"), [("clark_screen", "system_state"), ("clark_agent", "events"), ("clark_core", "events")]
)
async def test_a_role_hears_the_changes_it_watches(db, as_role, role, table):
    """A role without the select hears nothing and gets no error: `watch` would wake only every 30 s."""
    d = await as_role(role)
    slug = f"t-role-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    changes = watch(d, table, None)
    try:
        await anext(changes)
        assert joined(d)
        if table == "system_state":
            await db.update(table, {"emergency_stop": (await db.one(table, id=1))["emergency_stop"]}, id=1)
        else:
            await db.insert(table, {"agent_id": agent["id"], "source": "t", "body": "b", "dedup_key": slug})
        await asyncio.wait_for(anext(changes), 10)
    finally:
        await changes.aclose()
        await db.delete("agents", id=agent["id"])
