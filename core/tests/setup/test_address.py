"""`python -m clark.setup address`: what the first sign-in stores, in which order, and what a retry does."""

import io
import json
import sys

import pytest

from clark.common import config
from clark.common.hosted import HostedError, Session
from clark.external import hub
from clark.setup import __main__ as setup
from clark.setup import address

HOST = "clark.example.com/abcdefghij"
SEEDED = {
    "hooks.public_url": "https://clark-api.aston4215.com/hooks",
    "schedules.default_timezone": "Asia/Seoul",
    "google.pubsub": {"topic": "t", "account": None, "project": "clark-517201", "subscription": "s"},
}


class Pc:
    """This computer: its keyring, config.json, database and what the hub was asked. `fails`: the store that breaks."""

    def __init__(self, monkeypatch):
        self.keys, self.settings, self.asked, self.order = {}, json.loads(json.dumps(SEEDED)), [], []
        self.api_host = self.fails = None
        self.host = HOST
        self.refuses: Exception | None = None
        self.session = Session("access-1", "r", 0, "u")
        self.stdin = lambda text: monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        monkeypatch.setattr(address.keyring, "get_password", lambda s, n: self.keys.get(n))
        monkeypatch.setattr(address.keyring, "set_password", self._key)
        monkeypatch.setattr(address.config, "store_api_host", self._host)
        monkeypatch.setattr(address.config.Config, "load", lambda: None)
        monkeypatch.setattr(address.link, "load_config", dict)
        monkeypatch.setattr(address.link, "refresh_stored", lambda config: self.session)
        monkeypatch.setattr(address.hub, "address", self._ask)
        monkeypatch.setattr(address.tzlocal, "get_localzone_name", lambda: "Europe/Paris")

        async def connect(config, name):
            return self

        monkeypatch.setattr(address.Db, "connect", connect)

    def _store(self, what):
        if self.fails == what:
            self.fails = None
            raise OSError(f"{what} broke")
        if what not in self.order:
            self.order.append(what)

    def _key(self, service, name, value):
        self._store(name)
        self.keys[name] = value

    def _host(self, host):
        self._store("api_host")
        self.api_host = host

    def _ask(self, token, move):
        self.asked.append((token, move))
        if self.refuses:
            raise self.refuses
        return hub.Address(self.host, "tt-9f3a", "pk-7b2e")

    async def setting(self, key):
        return self.settings[key]

    async def update(self, table, values, key):
        self._store("settings")
        self.settings[key] = values["value"]

    def run(self, capsys, move=False):
        self.stdin(json.dumps({"move": move}))
        code = setup.main(["address"])
        text = capsys.readouterr().out
        assert not any(secret in text for secret in ("access-1", "tt-9f3a", "pk-7b2e"))
        last = json.loads(text.splitlines()[-1])
        assert ("done" in last) == (code == 0)
        return last


@pytest.fixture
def pc(monkeypatch):
    return Pc(monkeypatch)


def test_the_tunnel_token_is_stored_last(pc, capsys):
    assert pc.run(capsys) == {"done": True, "host": HOST}
    assert pc.order == ["api_host", "push.key", "settings", "tunnel.token"]
    assert pc.asked == [("access-1", False)]
    assert (pc.api_host, pc.keys) == (HOST, {"push.key": "pk-7b2e", "tunnel.token": "tt-9f3a"})


def test_a_sign_in_that_ended_is_named_and_no_network_is_not(pc, capsys, monkeypatch):
    def refresh(error):
        def fails(config):
            raise error

        monkeypatch.setattr(address.link, "refresh_stored", fails)

    refresh(HostedError("refresh_token_not_found", 400, gotrue=True))
    assert pc.run(capsys)["error"].startswith("signed_out: ")
    refresh(HostedError("http_error", 503))
    assert "signed_out" not in pc.run(capsys)["error"]
    assert pc.asked == []


def test_a_computer_with_a_tunnel_asks_nobody(pc, capsys):
    pc.keys["tunnel.token"] = "own"
    assert pc.run(capsys) == {"done": True, "host": None}
    assert (pc.asked, pc.order, pc.settings) == ([], [], SEEDED)


@pytest.mark.parametrize("fails", ["api_host", "push.key", "settings", "tunnel.token"])
def test_a_stop_at_any_point_is_finished_by_the_next_run(pc, capsys, fails):
    pc.fails = fails
    assert "broke" in pc.run(capsys)["error"] and "tunnel.token" not in pc.keys
    assert pc.run(capsys) == {"done": True, "host": HOST}
    assert pc.settings["hooks.public_url"] == f"https://{HOST}/hooks" and pc.keys["tunnel.token"] == "tt-9f3a"


def test_the_seeded_values_become_this_computers(pc, capsys):
    pc.run(capsys)
    assert pc.settings["hooks.public_url"] == f"https://{HOST}/hooks"
    assert pc.settings["schedules.default_timezone"] == "Europe/Paris"
    assert pc.settings["google.pubsub"] == {**SEEDED["google.pubsub"], "project": ""}


def test_only_values_still_the_defaults_change(pc, capsys):
    own = {
        "hooks.public_url": "https://own.example/hooks",
        "schedules.default_timezone": "America/New_York",
        "google.pubsub": {**SEEDED["google.pubsub"], "project": "own"},
    }
    pc.settings = dict(own)
    pc.run(capsys)
    assert pc.settings == own


def test_the_owner_keeps_the_pubsub_project(pc, capsys):
    pc.host = config.API_HOST
    pc.run(capsys)
    assert pc.settings["google.pubsub"] == SEEDED["google.pubsub"]
    assert pc.settings["hooks.public_url"] == f"https://{config.API_HOST}/hooks"


def test_a_time_zone_windows_cannot_name_leaves_the_default(pc, capsys, monkeypatch):
    monkeypatch.setattr(address.tzlocal, "get_localzone_name", lambda: "Nowhere/Atall")
    assert "done" in pc.run(capsys)
    assert pc.settings["schedules.default_timezone"] == "Asia/Seoul"


def test_another_main_pc_is_named_and_nothing_is_stored(pc, capsys):
    pc.refuses = hub.HubError("main_pc_exists", 409)
    assert "main_pc_exists" in pc.run(capsys)["error"] and pc.order == []
    pc.refuses = None
    assert "done" in pc.run(capsys, move=True) and pc.asked[-1] == ("access-1", True)


def test_a_signed_out_computer_is_told_to_sign_in(pc, capsys):
    pc.session = None
    assert "Sign in" in pc.run(capsys)["error"] and pc.asked == []


def test_store_api_host_keeps_the_other_fields(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text('{"mode": "local", "api_url": "a", "site": "https://example.com"}', encoding="utf-8")
    monkeypatch.setattr(config, "config_path", lambda: path)
    config.store_api_host(HOST)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "mode": "local", "api_url": "a", "site": "https://example.com", "api_host": HOST
    }  # fmt: skip
    with pytest.raises(ValueError, match="api_host"):
        config.store_api_host("https://clark.example.com")
    assert config.api_host() == HOST
