import json

import jwt

from clark.device import __main__ as device_main
from clark.kernel.db import JWT_SECRET, ROLES_ON, TOKEN_ENV, role_token
from clark.supervisor import cli, processes
from clark.supervisor.processes import _db_env  # the real one: the conftest keeps every other test off the keyring


def test_cli_run_knows_every_registered_process(monkeypatch):
    started = []
    monkeypatch.setattr(cli, "run_process", lambda name, main: started.append(name))
    monkeypatch.setattr(device_main, "main", lambda argv: started.append("device") or 0)  # no Db: its own main
    for name in processes.FIXED:
        assert cli.run(name) == 0
    assert started == list(processes.FIXED)


async def test_conditional_entry_is_desired_only_while_its_condition_holds(monkeypatch):
    on = [False]
    monkeypatch.setitem(processes.FIXED, "x", processes.Proc("x", "clark.x", when=lambda: on[0]))

    class NoAgents:
        async def select(self, *args, **kwargs):
            return []

    assert "x" not in await processes.desired(NoAgents(), local=False)
    on[0] = True
    assert (await processes.desired(NoAgents(), local=False))["x"][-2:] == ["-m", "clark.x"]


async def test_the_mcp_host_is_desired_only_while_a_server_is_shared():
    class Shared:
        value: list | None = None

        async def select(self, table, **kwargs):
            return [{"key": "mcp.shared", "value": self.value}] if table == "settings" else []

    db = Shared()
    for db.value in (None, []):
        assert "mcp-host" not in await processes.desired(db, local=False)
    db.value = ["echo"]
    assert (await processes.desired(db, local=False))["mcp-host"][-2:] == ["-m", "clark.mcp_host"]
    assert await processes.names(db, False) == list(await processes.desired(db, False))


async def test_names_are_the_desired_ones_without_a_hardware_probe(monkeypatch):
    """The status view asks for the names every few seconds on ui-api's loop: OpenVINO's first import there held every
    answer to the apps for over a second."""

    class OneAgent:
        async def select(self, *args, **kwargs):
            return [{"slug": "core"}]

    monkeypatch.setattr(processes, "server_argv", lambda: ["llama-server.exe"])
    monkeypatch.setattr(processes, "server_exe", lambda: "llama-server.exe")
    for local in (True, False):
        assert await processes.names(OneAgent(), local) == list(await processes.desired(OneAgent(), local))
    monkeypatch.setattr(processes, "server_argv", lambda: 1 / 0)
    assert "llm" in await processes.names(OneAgent(), True)
    monkeypatch.setattr(processes, "server_exe", lambda: None)
    assert "llm" not in await processes.names(OneAgent(), True)


def test_unknown_process_is_refused(capsys):
    assert cli.run("nope") == 1 and "Unknown process" in capsys.readouterr().err


def test_a_process_gets_a_key_of_its_role_only_while_that_is_on(monkeypatch, caplog):
    store, secret = {}, "s" * 40
    monkeypatch.setattr(processes.keyring, "get_password", lambda service, name: store.get(name))

    def role(name):
        env = _db_env(name)
        return env and jwt.decode(env[TOKEN_ENV], secret, ["HS256"])["role"]

    everyone = ["mcp-host", "browser", "computer-use", "agent:core", "agent:mail", "memory", "ui-api", "tunnel"]
    store[JWT_SECRET], store["service_key"] = secret, role_token("service_role", secret)
    assert [role(n) for n in everyone] == [None] * 8  # off: as before
    store[ROLES_ON] = json.dumps(["mcp-host", "agent:mail"])
    assert [role(n) for n in everyone] == ["clark_mcp_host", None, None, None, "clark_agent", None, None, None]
    store[ROLES_ON] = json.dumps(["*"])
    roles = ["clark_mcp_host", "clark_screen", "clark_screen", "clark_core", "clark_agent"]
    assert [role(n) for n in everyone] == [*roles, None, None, None]
    store["service_key"] = role_token("service_role", "the stack was set up again" * 2)
    assert role("browser") is None and "service key" in caplog.text
    del store[JWT_SECRET]
    assert role("browser") is None
