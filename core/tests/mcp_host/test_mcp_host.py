import asyncio
import contextlib
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from clark.agent import mcp_client
from clark.agent.mcp_client import McpServers
from clark.common import config
from clark.kernel import shared_mcp
from clark.mcp_host import server

FAKE = str(Path(__file__).parent / "fake_mcp.py")
LIMIT = 300  # seconds: only ends a test that hangs (a Python process can take many seconds to start on a busy PC)
KEY = {"X-Clark-Key": "test-control-key"}


class FakeDb:
    def __init__(self, *rows, shared=()):
        self.rows, self.shared = list(rows), list(shared)

    async def select(self, table, *, name=None, in_=None, key=None):
        if table == "settings":
            assert key == shared_mcp.SETTING
            return [{"key": key, "value": self.shared}] if self.shared else []
        return [dict(r) for r in self.rows if r["name"] == name or (in_ and r["name"] in in_["name"])]

    async def update(self, table, values, *, is_null=(), **eq):
        hit = [r for r in self.rows if r["name"] == eq["name"] and all(r[c] is None for c in is_null)]
        for r in hit:
            r.update(values)
        return hit


class World:
    """A host and Agents of one database."""

    def __init__(self, db, log):
        self.db, self.log, self.agents, self.reports = db, log, [], []
        self.host = server.McpHost(db)

    def lines(self, what="start"):
        return self.log.read_text().split().count(what) if self.log.exists() else 0

    async def agent(self, *names) -> McpServers:
        async def report(body):
            self.reports.append(body)

        mcp = await McpServers.open(self.db, {"permissions": {"mcp": list(names or ["fake"])}}, report)  # type: ignore[arg-type]
        self.agents.append(mcp)
        await asyncio.wait([s._ready for s in mcp._servers])  # type: ignore[list-item]
        return mcp


def row(log, name="fake", *extra, **fields):
    return {
        "name": name,
        "transport": "stdio",
        "command": sys.executable,
        "args": [FAKE, str(log), *extra],
        "url": None,
        "env_keys": [],
        "enabled": True,
        "tool_pins": None,
        **fields,
    }


@pytest.fixture
async def world(tmp_path, monkeypatch):
    for module in (config, mcp_client):
        monkeypatch.setattr(module, "control_key", lambda: KEY["X-Clark-Key"])
    log = tmp_path / "log"
    w = World(FakeDb(row(log), shared=["fake"]), log)
    async with asyncio.timeout(LIMIT), server.listen(w.host, port=0) as srv:
        monkeypatch.setattr(mcp_client, "HOST_URL", f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/server/")
        try:
            yield w
        finally:
            await asyncio.gather(*(a.aclose() for a in w.agents))
            await w.host.close()


async def until(true):
    async with asyncio.timeout(LIMIT):
        while not true():
            await asyncio.sleep(0.02)


async def test_a_server_is_shared_only_when_the_owner_says_so(world):
    world.db.shared = []
    a, b = await asyncio.gather(world.agent(), world.agent())
    pids = {(await m.call("fake", "pid", {}))[0] for m in (a, b)}
    assert len(pids) == 2 and not world.host.servers
    world.db.shared = ["fake"]  # both follow at their next read of the rows
    await asyncio.gather(a.refresh(), b.refresh())
    await asyncio.gather(a.wait_started(), b.wait_started())
    assert len({(await m.call("fake", "pid", {}))[0] for m in (a, b)} | pids) == 3
    assert world.reports == []


async def test_a_shared_server_looks_the_same_as_an_own_one(world):
    shared = await world.agent()
    world.db.shared = []
    own = await world.agent()  # the pins the first one adopted fit this one's listing: the definitions are the same
    assert [t.model_dump() for t in shared._servers[0].raw] == [t.model_dump() for t in own._servers[0].raw]
    assert len(shared.tools()) == len(own.tools()) > 0 and shared.read_only("fake", "pid")
    calls = [("echo", {"text": "글", "extra": {"a": None}}), ("fails", {}), ("echo", {}), ("nothing", {})]
    for tool, args in calls:
        assert await shared.call("fake", tool, args) == await own.call("fake", tool, args), tool
    assert world.reports == []


async def test_a_setting_that_is_no_list_shares_nothing():
    class Db:
        async def select(self, table, *, key):
            return [{"key": key, "value": "fake"}]

    assert await shared_mcp.names(Db()) == []


async def test_slow_calls_do_not_wait_for_each_other(world):
    a, b = await asyncio.gather(world.agent(), world.agent())
    slow = [asyncio.create_task(m.call("fake", "slow", {"seconds": 3600})) for m in (a, a)]
    await until(lambda: world.lines("slow") == 2)
    assert (await b.call("fake", "pid", {}))[1] is False and (await a.call("fake", "pid", {}))[1] is False
    slow[0].cancel()  # a cancelled run ends its own call in the server, and no other
    await until(lambda: world.lines("cancelled") == 1)
    assert not slow[1].done()
    await a.aclose()  # an Agent that ends takes its calls with it; the other one's server stays
    world.agents.remove(a)
    await until(lambda: world.lines("cancelled") == 2)
    assert (await b.call("fake", "pid", {}))[1] is False and world.lines() == 1
    await asyncio.gather(*slow, return_exceptions=True)


async def test_a_crash_is_each_agents_server_gone_and_no_call_is_repeated(world):
    a, b, idle = await asyncio.gather(world.agent(), world.agent(), world.agent())
    waiting = asyncio.create_task(b.call("fake", "slow", {"seconds": 3600}))
    await until(lambda: world.lines("slow") == 1)
    text, failed = await a.call("fake", "crash", {})
    assert failed and "stopped answering; it is started again at the next call" in text
    text, failed = await waiting
    assert failed and "stopped answering" in text
    assert len(world.reports) == 2 and all("stopped answering" in r for r in world.reports)
    await idle.refresh()  # between its calls: connected again without a report
    await until(lambda: idle._servers[0].client)
    pids = {(await m.call("fake", "pid", {}))[0] for m in (a, b, idle)}
    assert len(pids) == 1 and world.lines() == 2 and world.lines("slow") == 1 and len(world.reports) == 2


async def test_a_host_that_ends_is_the_same_and_is_waited_for(world, monkeypatch):
    a = await world.agent()
    monkeypatch.setattr(mcp_client, "HOST_RETRY_SECONDS", 0.05)
    url = mcp_client.HOST_URL
    waiting = asyncio.create_task(a.call("fake", "slow", {"seconds": 3600}))
    await until(lambda: world.lines("slow") == 1)
    monkeypatch.setattr(mcp_client, "HOST_URL", "ws://127.0.0.1:1/server/")  # nothing listens there
    for ws in next(iter(world.host.servers.values())).sessions:
        ws.transport.abort()  # what a killed process looks like
    text, failed = await waiting
    assert failed and "stopped answering" in text and len(world.reports) == 1
    back = asyncio.create_task(a.call("fake", "pid", {}))
    await asyncio.sleep(0.3)
    assert not back.done()
    monkeypatch.setattr(mcp_client, "HOST_URL", url)
    assert (await back)[1] is False and world.lines("slow") == 1
    monkeypatch.setattr(mcp_client, "HOST_WAIT_SECONDS", 0)
    monkeypatch.setattr(mcp_client, "HOST_URL", "ws://127.0.0.1:1/server/")
    await world.agent()
    assert world.reports[-1] == "MCP server fake could not start: RuntimeError: the mcp-host process is not running."


async def test_a_new_tool_is_withheld_from_every_agent(world):
    a, b = await asyncio.gather(world.agent(), world.agent())
    assert (await a.call("fake", "add_tool", {}))[1] is False
    for m in (a, b):
        await until(lambda m=m: any(t.name == "extra" for t in m._servers[0].raw))
        assert "mcp__fake__extra" not in {t.name for t in m.tools()}
        assert "is not accepted" in (await m.call("fake", "extra", {}))[0]


async def test_the_process_ends_with_its_last_agent_and_on_a_change(world):
    a, b = await asyncio.gather(world.agent(), world.agent())
    world.db.rows[0]["args"] = [*world.db.rows[0]["args"], "changed"]
    await a.reconcile()
    await a.wait_started()
    assert len(world.host.servers) == 2 and world.lines() == 2  # b still has the server it knows
    assert (await b.call("fake", "pid", {}))[1] is False
    await b.reconcile()
    await b.wait_started()
    await until(lambda: len(world.host.servers) == 1)
    assert world.lines() == 2
    world.db.rows[0]["enabled"] = False
    await asyncio.gather(a.reconcile(), b.reconcile())
    await until(lambda: not world.host.servers)
    assert world.reports == []


async def test_a_server_that_does_not_start_says_why_and_is_tried_again(world):
    good = world.db.rows[0]["args"]
    world.db.rows[0]["args"] = [*good, "fail"]
    a = await world.agent()
    assert (
        len(world.reports) == 1
        and "fake could not start: RuntimeError: MCPError: Connection closed" in world.reports[0]
    )
    world.db.rows[0]["args"] = good
    await a.refresh()
    await a.wait_started()
    assert (await a.call("fake", "pid", {}))[1] is False


async def test_env_values_reach_the_shared_server_from_the_hosts_own_read(world, monkeypatch):
    stored = {"mcp.fake.env.TOKEN": "s3cret"}
    monkeypatch.setattr(mcp_client.keyring, "get_password", lambda service, entry: stored.get(entry))
    world.db.rows[0]["env_keys"] = ["TOKEN"]
    a = await world.agent()
    assert (await a.call("fake", "env_value", {"key": "TOKEN"}))[0] == "s3cret"
    stored["mcp.fake.env.TOKEN"] = "another"  # replaced: the process with the old one ends
    await a.reconcile()
    await a.wait_started()
    assert (await a.call("fake", "env_value", {"key": "TOKEN"}))[0] == "another"
    await until(lambda: len(world.host.servers) == 1)


async def close_code(url, **headers):
    async with connect(url, additional_headers=headers) as ws:
        with contextlib.suppress(ConnectionClosed):
            await asyncio.wait_for(ws.recv(), LIMIT)
        return ws.close_code


async def test_only_with_the_key_never_from_a_page_and_only_shared_servers(world):
    url = mcp_client.HOST_URL
    world.db.rows += [
        row(world.log, "private"),
        row(world.log, "off", enabled=False),
        row(world.log, "web", transport="http"),
    ]
    world.db.shared = ["fake", "off", "web"]
    assert (
        await close_code(f"{url}fake") == await close_code(f"{url}fake", **{"X-Clark-Key": "wrong"}) == server.REFUSED
    )
    for name in ("private", "off", "web", "none", ""):
        assert await close_code(url + name, **KEY) == server.UNKNOWN, name
    with pytest.raises(InvalidStatus):
        async with connect(f"{url}fake", origin="http://evil.example", additional_headers=KEY):  # type: ignore[arg-type]
            pass
    assert world.lines() == 0
