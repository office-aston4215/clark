import json
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from supabase import AsyncClientOptions, acreate_client

from clark.agent import voice as agent_voice
from clark.agent.run import core_run
from clark.common import logs
from clark.common.config import Config
from clark.common.testing import made_since, no_installed_services, pytest_collection_modifyitems  # noqa: F401 - shared guards
from clark.device_link import relay
from clark.device_link import server as device_link_server
from clark.external import tunnel
from clark.kernel import db as db_module
from clark.kernel import proc
from clark.kernel.db import Db, role_token
from clark.kernel.one_write import one_write_client
from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.memory.server import tools
from clark.supervisor import processes

PROBE_TIMEOUT_SECONDS = 2  # only for the "is the stack there" probe, not for real work
OWNER_TABLES = {"messages": "message_content", "memories": "memory_content"}  # read-only views: rows go from these
ROLE = os.environ.get("CLARK_TEST_ROLE")  # `test_stack.py --role ROLE`: Clark's code runs with that role's key
refused: list[str] = []  # what the database refused that role, shown at the end: an audit row's refusal fails no test


class RoleDb(Db):
    """The test's own reads and writes keep the service key; every request Clark's code makes has the role's. Code the
    test runs in another process's place (ui-api's, say) is refused too: read each refusal by who really calls it."""

    def __init__(self, service, role):
        self._service, self._role = service, role
        super().__init__(service)

    @property
    def client(self):
        frame = sys._getframe(1)
        while frame.f_back and frame.f_code.co_filename == db_module.__file__:
            frame = frame.f_back  # an awaited method's caller is the frame below it
        at = Path(frame.f_code.co_filename)
        return self._service if Path(__file__).parent in at.parents or at.name == "testing.py" else self._role

    @client.setter
    def client(self, value):
        if value is not self._service:  # a test's fake is everyone's
            self._service = self._role = value


async def _role_db(cfg: Config, service: Db, role: str) -> RoleDb:
    async def note(response: httpx.Response) -> None:
        if response.status_code in (401, 403):
            await response.aread()
            test = os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0]
            refused.append(f"{response.request.method} {response.request.url.path} {response.text[:160]} [{test}]")

    http = one_write_client()
    http.event_hooks["response"].append(note)
    options = AsyncClientOptions(headers={"x-clark-actor": "test"}, httpx_client=http)
    key = role_token(role, os.environ["CLARK_TEST_JWT_SECRET"])
    return RoleDb(service.client, await acreate_client(cfg.api_url, key, options))


def pytest_terminal_summary(terminalreporter):
    for line in sorted(set(refused)):
        terminalreporter.write_line(f"REFUSED {line}")


@pytest.fixture(autouse=True)
def no_installed_tunnel(tmp_path):
    """No test sees the installed cloudflared: a Runner never starts the real tunnel, and `processes.bootstrap()` never
    reads the real `tunnel.token` from keyring; nor the real `device.session` (the `device` process is never desired).
    Its own MonkeyPatch: an autouse fixture holding the shared `monkeypatch` would make that fixture outlive `db`, so a
    test's patch of `db.client` would still be in place at `db` teardown."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tunnel, "RUNTIME_DIR", tmp_path / "cloudflared")
        mp.setattr(processes, "_db_env", lambda name: None)  # nor the real `db.roles`
        mp.setitem(processes.FIXED, "device", processes.Proc("device", "clark.device", when=lambda: False))
        # A Core Executor's voice link never reaches the installed `voice`: it would speak test spans on the owner's
        # devices while Clark runs beside the isolated test stack. Port 1: nothing listens, the link only retries.
        mp.setattr(core_run, "VOICE_URL", "ws://127.0.0.1:1/core")
        mp.setattr(device_link_server, "VOICE_URL", "ws://127.0.0.1:1")  # a device's relay, likewise
        for link in (agent_voice, relay):  # and neither reads the installed Clark's keyring
            mp.setattr(link, "control_key", lambda: "test-control-key")
        yield


@pytest.fixture(autouse=True)
def test_folders(tmp_path):
    """Logs and Agent folders a test makes go to its tmp_path, never to the real data/logs and data/agents (D-AW).
    Its own MonkeyPatch, for the reason given at `no_installed_tunnel`."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(logs, "LOG_DIR", tmp_path / "logs")
        mp.setattr(proc, "AGENTS_DIR", tmp_path / "agents")
        yield


async def _new_rows(
    db: Db, agent_ids: set[str], since: str, group_ids: set[str] | None = None, mcp_ids: set[str] | None = None
) -> dict[str, list[dict]]:
    """Rows made since `since` (`made_since`), Agents not in `agent_ids` and, when `group_ids` or `mcp_ids`
    is given (neither has a creation time), Agent Groups and MCP servers not in it."""
    rows = {"agents": [a for a in await db.select("agents") if a["id"] not in agent_ids]}
    if group_ids is not None:
        rows["agent_groups"] = [g for g in await db.select("agent_groups") if g["id"] not in group_ids]
    if mcp_ids is not None:
        rows["mcp_servers"] = [m for m in await db.select("mcp_servers") if m["id"] not in mcp_ids]
    for table, made in (
        ("messages", "created_at"),
        ("tasks", "created_at"),
        ("events", "created_at"),
        ("triggers", "created_at"),
        ("memories", "created_at"),
        ("documents", "created_at"),
        ("entities", "created_at"),
        ("devices", "created_at"),
        ("removed_devices", "removed_at"),
        ("mem_clients", "created_at"),
        ("ingest_sources", "created_at"),
        ("device_sessions", "started_at"),
        ("device_recipes", "created_at"),
        ("credentials", "created_at"),
        ("model_limits", "created_at"),
    ):
        rows[table] = await db.select(table, gt={made: since})
    return {table: found for table, found in rows.items() if found}


async def _settings(db: Db) -> dict:
    return {row["key"]: row["value"] for row in await db.select("settings")}


async def put_back_settings(db: Db, before: dict) -> list[str]:
    """Puts back every setting whose value differs from `before` (keys come only from migrations: none is added or
    removed by a test); returns each changed key with the value found."""
    changed = []
    for key, value in (await _settings(db)).items():
        if key in before and value != before[key]:
            await db.rpc("setting_set", p_key=key, p_value=before[key])  # a JSON null too, which `update` cannot write
            changed.append(f"{key}={json.dumps(value)[:80]}")
    return changed


async def supervisor_live(db: Db) -> bool:
    """True while a Supervisor's heartbeat is fresh on the database's clock (D-V)."""
    rows = await db.select("heartbeats", kind="process", id="supervisor")
    if not rows:
        return False
    age = datetime.fromisoformat(await db.rpc("db_now")) - datetime.fromisoformat(rows[0]["at"])
    return age.total_seconds() < 3 * HEARTBEAT_SECONDS


@pytest.fixture
async def db():
    """A Db against the isolated test stack; never connect to the installed Clark."""
    try:
        cfg = Config.load_test()
    except ValueError as e:
        pytest.skip(str(e))
    try:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS) as probe:
            await probe.get(cfg.api_url)  # any HTTP answer will do
    except (OSError, httpx.HTTPError) as e:  # no config file, or nothing listening
        pytest.skip(f"stack does not answer: {e}")
    d = await Db.connect(cfg, "test")
    if await supervisor_live(d):
        await d.client.remove_all_channels()
        pytest.skip("the Clark Supervisor is running on this stack")
    agent_ids = {a["id"] for a in await d.select("agents")}
    group_ids = {g["id"] for g in await d.select("agent_groups")}
    mcp_ids = {m["id"] for m in await d.select("mcp_servers")}
    settings = await _settings(d)
    started = await made_since(d)
    as_role = await _role_db(cfg, d, ROLE) if ROLE else None
    try:
        yield as_role or d
        # Settings first: a test value left in a setting (a test owner in devices.auth refuses every other
        # test's device) is put back here, then the test fails. A test still restores its own; this catches a failed
        # restore before the next run could take the test value as the one to restore.
        failures = []
        if changed := await put_back_settings(d, settings):
            failures.append("left settings changed, put back: " + "; ".join(changed))
        # D-AW: a test removes what it made. Whatever is left is removed here (Agents last; the rest of theirs
        # cascades), then the test fails, so a leak is fixed in the test instead of piling up on the stack.
        # This database is exclusively owned by the test runner. Installed Clark data is never a cleanup target.
        left = await _new_rows(d, agent_ids, started, group_ids, mcp_ids)
        for table in (
            "messages",
            "tasks",
            "events",
            "triggers",
            "memories",
            "documents",
            "entities",
            "devices",
            "removed_devices",
            "mem_clients",
            "ingest_sources",
            "device_sessions",
            "device_recipes",
            "credentials",
            "model_limits",
            "agent_groups",
            "mcp_servers",
            "agents",
        ):
            for row in left.get(table, []):  # a view is read here, its row deleted from the table that owns it
                await d.delete(OWNER_TABLES.get(table, table), **_key_of(table, row))
        if left:
            failures.append(
                "left rows behind, removed: " + "; ".join(_shown(t, r) for t, rows in left.items() for r in rows)
            )
        if failures:
            pytest.fail(" | ".join(failures))
    finally:
        for client in {d.client, as_role._role} if as_role else {d.client}:
            await client.remove_all_channels()


@pytest.fixture
def fresh_settings(db, monkeypatch):
    """For tests where another Db (ui-api's) writes settings: the test's Db, with no Realtime to invalidate its
    five-second cache, reads them fresh."""
    read = db.setting

    async def setting(key):
        db.invalidate_settings()
        return await read(key)

    monkeypatch.setattr(db, "setting", setting)


def _key_of(table: str, row: dict) -> dict:
    """The columns that name `row` in its table."""
    if table == "credentials":
        return {"name": row["name"]}
    if table == "model_limits":
        return {k: row[k] for k in ("provider", "model", "credential")}
    return {"id": row["id"]}


def _shown(table: str, row: dict) -> str:
    """A removed row as the failure names it: its table, id and what tells it apart."""
    if table == "memories":
        return f"{table} {row['id']}"  # never its content or its source note
    hint = (
        row.get("slug")
        or row.get("title")
        or row.get("kind")
        or row.get("name")
        or row.get("source")
        or row.get("model")
        or ""
    )
    body = (row.get("body") or "")[:60].replace("\n", " ")
    return " ".join(part for part in (table, row.get("id"), hint, repr(body) if body else "") if part)


class FakeModels:
    """memory's models stood in: a fixed query vector; the reranker scores texts by their position, so it
    reverses the fused order. `reranked` keeps every list it was given, `embedded` every list of index texts."""

    def __init__(self):
        self.reranked: list[list[str]] = []
        self.embedded: list[list[str]] = []

    async def query(self, db, text):
        return [1.0] + [0.0] * 1023

    async def passages(self, db, texts, wait):
        self.embedded.append(list(texts))
        return [[1.0] + [0.0] * 1023 for _ in texts]

    async def rerank(self, db, query, texts):
        self.reranked.append(texts)
        return [float(i) for i in range(len(texts))]


@pytest.fixture
def fake_models(monkeypatch):
    fake = FakeModels()
    monkeypatch.setattr(tools, "MODELS", fake)
    return fake
