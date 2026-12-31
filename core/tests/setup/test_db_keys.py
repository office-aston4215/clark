"""The owner's switch for this computer's own database keys. The distro, the stack, the pause and the keyring are
fakes: nothing here starts wsl.exe or reads the real keyring."""

import _thread
import io
import json
import signal
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from keyring.errors import PasswordDeleteError, PasswordSetError

from clark.common.config import Config
from clark.kernel.db import JWT_SECRET, ROLES_ON, role_token
from clark.setup import __main__ as setup
from clark.setup import db_keys

PUBLIC = "the-secret-the-cli-publishes-for-every-installation"


@pytest.fixture
def pc(monkeypatch, capsys):
    """A computer whose stack signs with the secret in its `.env`, else the published one."""
    s = SimpleNamespace(
        store={"service_key": role_token("service_role", PUBLIC)}, env=None, ran=[], events=[], broken=False, status=200
    )
    s.mode = "local"

    def run(argv, what, stdin=None):
        s.ran.append(argv)
        if argv[-1] == db_keys.WRITE:
            s.env = stdin.decode().partition("=")[2].strip()
        elif argv[-1].startswith("rm -f"):
            s.env = None

    async def check(cfg, secret):
        s.events.append("check")
        if s.broken:
            raise db_keys.SetupError("Realtime does not accept the new key.")

    def config():
        return Config(s.mode, "http://127.0.0.1:1", "db", s.store["service_key"], "auth")  # type: ignore[arg-type]

    @asynccontextmanager
    async def paused(db):
        s.events.append("pause")
        try:
            yield
        finally:
            s.events.append("resume")

    def delete(service, name):
        if s.store.pop(name, None) is None:
            raise PasswordDeleteError

    monkeypatch.setattr(db_keys, "_run", run)
    monkeypatch.setattr(db_keys, "_check", check)
    monkeypatch.setattr(db_keys, "paused", paused)
    monkeypatch.setattr(
        db_keys,
        "_local_config",
        lambda argv, auth: Config(
            "local", "http://127.0.0.1:1", "db", role_token("service_role", s.env or PUBLIC), auth
        ),
    )
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: config()))
    monkeypatch.setattr(Config, "save", lambda self: s.store.update(service_key=self.service_key))
    monkeypatch.setattr(db_keys.keyring, "get_password", lambda service, name: s.store.get(name))
    monkeypatch.setattr(db_keys.keyring, "set_password", lambda service, name, value: s.store.update({name: value}))
    monkeypatch.setattr(db_keys.keyring, "delete_password", delete)
    monkeypatch.setattr(db_keys.httpx, "get", lambda url, headers: SimpleNamespace(status_code=s.status))
    s.last = lambda: json.loads(capsys.readouterr().out.splitlines()[-1])
    return s


def roles(monkeypatch, value) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(value)))
    return setup.main(["db-roles"])


def test_the_secret_goes_to_the_stack_and_the_keyring_and_back(pc, monkeypatch):
    assert setup.main(["own-secret"]) == 0
    secret = pc.store[JWT_SECRET]
    assert pc.env == secret and len(secret) >= 32 and db_keys.signed_with(pc.store["service_key"], secret)
    assert pc.events == ["pause", "check", "resume"]
    assert not any(secret in part for argv in pc.ran for part in argv)  # an argv is there for every program to read
    assert roles(monkeypatch, ["mcp-host"]) == 0
    assert setup.main(["own-secret-undo"]) == 0
    assert pc.env is None and db_keys.signed_with(pc.store["service_key"], PUBLIC)
    assert JWT_SECRET not in pc.store and ROLES_ON not in pc.store


def test_a_stack_that_does_not_take_the_secret_gets_the_old_one_back(pc):
    assert setup.main(["own-secret"]) == 0
    before = dict(pc.store)
    pc.broken = True
    assert setup.main(["own-secret"]) == 1
    assert "Nothing was changed: Realtime" in pc.last()["error"]
    assert pc.env == before[JWT_SECRET] == pc.store[JWT_SECRET] and pc.events[-1] == "resume"
    assert db_keys.signed_with(pc.store["service_key"], pc.env)


@pytest.mark.parametrize("command", ["own-secret", "own-secret-undo"])
def test_ctrl_c_does_not_part_the_stack_from_the_keyring(pc, monkeypatch, command):
    """The stack's start goes on in a worker thread: an interrupt would leave it signing with a secret nobody kept."""
    assert setup.main(["own-secret"]) == 0
    run, before = db_keys._run, signal.getsignal(signal.SIGINT)

    def interrupted(argv, what, stdin=None):
        run(argv, what, stdin)
        if argv[-1] == "start":
            _thread.interrupt_main()
            time.sleep(0.1)  # for the main thread to take it

    monkeypatch.setattr(db_keys, "_run", interrupted)
    assert setup.main([command]) == 0
    assert pc.env == pc.store.get(JWT_SECRET) and (pc.env is None) == (command == "own-secret-undo")
    assert db_keys.signed_with(pc.store["service_key"], pc.env or PUBLIC)
    assert signal.getsignal(signal.SIGINT) is before


def test_a_way_back_that_fails_too_names_the_repair(pc, monkeypatch):
    run = db_keys._run

    def broken(argv, what, stdin=None):
        run(argv, what, stdin)
        if argv[-1] == "start":
            raise db_keys.SetupError("The stack did not start.")

    monkeypatch.setattr(db_keys, "_run", broken)
    assert setup.main(["own-secret"]) == 1
    error = pc.last()["error"]
    assert "may not match" in error and "own-secret-undo" in error and "Nothing was changed" not in error


def test_undo_repairs_a_change_that_was_killed(pc, monkeypatch):
    """Killed while the stack starts: its secret is in the distro alone, and the stored key is not the stack's. The
    owner was told the repair before that, and it needs neither the lost secret nor a key that works."""
    run = db_keys._run

    class Killed(BaseException):
        pass

    def killed(argv, what, stdin=None):
        run(argv, what, stdin)
        if argv[-1] == "start":
            raise Killed

    monkeypatch.setattr(db_keys, "_run", killed)
    with pytest.raises(Killed):
        setup.main(["own-secret"])
    assert pc.env and not db_keys.signed_with(pc.store["service_key"], pc.env)
    assert "own-secret-undo" in pc.last()["log"]
    monkeypatch.setattr(db_keys, "_run", run)
    assert setup.main(["own-secret-undo"]) == 0
    assert pc.env is None and db_keys.signed_with(pc.store["service_key"], PUBLIC)


def test_a_keyring_that_refuses_the_secret_gets_the_old_one_back(pc, monkeypatch):
    def full(service, name, value):
        raise PasswordSetError

    monkeypatch.setattr(db_keys.keyring, "set_password", full)
    assert setup.main(["own-secret"]) == 1
    assert pc.env is None and db_keys.signed_with(pc.store["service_key"], PUBLIC)


def test_hosted_has_no_secret_of_ours(pc):
    pc.mode = "hosted"
    assert setup.main(["own-secret"]) == 1 and pc.ran == [] and pc.events == []


def test_roles_are_switched_on_only_for_a_stack_that_takes_them(pc, monkeypatch):
    assert roles(monkeypatch, ["mcp-host"]) == 1 and "own-secret first" in pc.last()["error"]
    assert setup.main(["own-secret"]) == 0
    pc.status = 401  # no such role: the migration is not applied
    assert roles(monkeypatch, ["mcp-host"]) == 1 and "migrate" in pc.last()["error"]
    pc.status = 200
    for wrong in ("mcp-host", [1], ["mcphost"], ["ui-api"]):
        assert roles(monkeypatch, wrong) == 1
    assert ROLES_ON not in pc.store
    assert roles(monkeypatch, ["mcp-host", "agent:*"]) == 0
    assert json.loads(pc.store[ROLES_ON]) == ["mcp-host", "agent:*"]
    assert roles(monkeypatch, []) == 0 and pc.store[ROLES_ON] == "[]"
