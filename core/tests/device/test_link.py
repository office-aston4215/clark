"""The device app against the real `device-link` handler, in-process, over a fake database (no stack needed). The
hosted project is a test ES256 key; keyring is a dict."""

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import time
import uuid
from datetime import UTC, datetime

import httpx
import jwt
import keyring
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from websockets.asyncio.server import serve

from clark.common import hosted
from clark.device import link as device
from clark.device.outbox import Outbox
from clark.device_link import server
from clark.protocol.contracts import (
    OUTDATED,
    PROTOCOL,
    Ack,
    BinaryFrame,
    EmergencyStop,
    ReadCritical,
    Stop,
    TokensWanted,
    Welcome,
    from_device,
)

REAL_HARDWARE_ID = device.hardware_id  # the autouse fixture below replaces it: no test reads this PC's MachineGuid

URL = "https://example.supabase.co"
OWNER = str(uuid.uuid4())
KEY = ec.generate_private_key(ec.SECP256R1())
WAIT = 10  # test-only bound on waiting for the link
AT = "2026-12-09T08:30:00.123456+00:00"
CRITICAL_ID = str(uuid.uuid4())


class FakeJwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": KEY.public_key()})()


def token(exp: int = 3600) -> str:
    claims = {"sub": OWNER, "aud": "authenticated", "aal": "aal2", "exp": int(time.time()) + exp}
    return jwt.encode(claims, KEY, algorithm="ES256", headers={"kid": "k1"})


def session(exp: int = 3600, refresh_token: str = "r1") -> hosted.Session:
    return hosted.Session(token(exp), refresh_token, int(time.time()) + exp, OWNER)


class FakeDb:
    """The calls device-link's handler makes: the device row, the notify_state row, the read updates."""

    def __init__(self, state: dict | None = None):
        self.state = state or {}
        self.devices: dict[str, dict] = {}
        self.queues: dict[str, dict] = {}
        self.hellos = 0
        self.auths = 0  # hellos and auths checked by the link, accepted or not
        self.writes: list[tuple] = []

    async def upsert(self, table, row):
        if table == "device_queues":
            self.queues[row["device_id"]] = dict(row)
            return dict(row)
        self.hellos += 1
        device = self.devices.setdefault(row["id"], dict.fromkeys(("screen_on", "locked", "earphones", "at_home")))
        device.update(row)
        return dict(device)

    async def core(self):
        return {"id": "core"}

    async def select(self, table, **match):
        if table == "notify_state":
            return [{"state": self.state}]
        if table == "devices":
            order = match.pop("order", None)
            rows = [dict(d) for d in self.devices.values() if all(d.get(k) == v for k, v in match.items())]
            return sorted(rows, key=lambda d: d.get(order) or "") if order else rows
        if table == "device_queues":
            return [dict(self.queues[match["device_id"]])] if match["device_id"] in self.queues else []
        return []  # no device triggers

    async def rpc(self, name, **args):
        self.writes.append(("rpc", name, args))  # audit_write
        if name == "device_accept":
            self.queues[args["p_device"]]["last_seq"] = args["p_message"]["seq"]
            return {"outcome": "applied", "duplicate": False}
        return None

    async def update(self, table, values, **match):
        if table == "device_queues":
            self.queues[match["device_id"]].update(values)
            return [dict(self.queues[match["device_id"]])]
        if table == "devices":
            if match["id"] not in self.devices:  # removed: as PostgREST, nothing updated
                return []
            self.devices[match["id"]].update(values)
            return [dict(self.devices[match["id"]])]
        self.writes.append((table, values, match))
        return []


@contextlib.asynccontextmanager
async def link(db, port: int = 0, owner: str = OWNER):
    """device-link's handler on 127.0.0.1; the yielded port is reused to restart it."""
    handler = server.Link(db, verifier=lambda url: hosted.Verifier(url, jwks=FakeJwks()))

    async def auth():
        db.auths += 1
        return {"url": URL, "publishable_key": None, "owner_user_id": owner}

    handler.auth = auth
    async with serve(handler.handler, "127.0.0.1", port, process_request=handler.process_request) as s:
        yield s.sockets[0].getsockname()[1]


def config(port: int) -> dict:
    return {
        "url": f"ws://127.0.0.1:{port}/devices",
        "device_id": str(uuid.uuid4()),
        "name": "test laptop",
        "hosted_url": URL,
        "publishable_key": "pk",
    }


@pytest.fixture(autouse=True)
def no_real_hardware_id(monkeypatch):
    monkeypatch.setattr(device, "hardware_id", lambda: None)


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    """No test here is about how long the app waits before it tries again (test_reconnect.py is)."""
    monkeypatch.setattr(device, "RECONNECT_FIRST_SECONDS", 0.05)
    monkeypatch.setattr(device, "SIGNIN_POLL_SECONDS", 0.01)


@pytest.fixture
def polls(monkeypatch):
    """`await polls(n)`: the app has looked for a new sign-in `n` more times."""
    seen, load = [], device.load_session

    def counted():
        seen.append(1)
        return load()

    async def more(n: int) -> None:
        target = len(seen) + n
        await until(lambda: len(seen) >= target)

    monkeypatch.setattr(device, "load_session", counted)
    return more


@pytest.fixture
def vault(monkeypatch):
    store = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: store.get((service, name)))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: store.__setitem__((service, name), value))
    monkeypatch.setattr(keyring, "delete_password", lambda service, name: store.pop((service, name)))
    return store


async def until(check) -> None:
    for _ in range(WAIT * 20):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("not reached in time")


def a_state(version: int) -> dict:
    return {
        "version": version,
        "reports": {"count": 1, "high": 0, "through": AT},
        "critical": [],
        "stop": False,
        "approvals": [],
        "core_down": False,
        "home": None,
    }


@contextlib.asynccontextmanager
async def running(app):
    """`app.run()` as a task, cancelled however the test ends."""
    task = asyncio.create_task(app.run())
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_link_reconnects_and_resends_state(vault):
    fields = ("screen_on", "locked", "earphones")
    first, notified = FakeDb(a_state(1)), []
    first_link = link(first)
    port = await first_link.__aenter__()
    app = device.Device(config(port), session(), on_notify=notified.append)
    app.update({"screen_on": True, "locked": False, "earphones": False})
    id_ = app.config["device_id"]
    async with running(app):
        try:
            await until(lambda: first.devices.get(id_, {}).get("earphones") is False)
            await until(lambda: notified)
            assert notified[0].reports.count == 1
            app.update({"earphones": True})
            await until(lambda: first.devices[id_]["earphones"] is True)
        finally:
            await first_link.__aexit__(None, None, None)
        # device-link is gone: the app changes state and is tapped meanwhile, and keeps reconnecting
        app.update({"locked": True})
        app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
        second = FakeDb()  # a restarted link that never saw the earlier state messages
        async with link(second, port):
            await until(lambda: second.writes)
            assert {f: second.devices[id_][f] for f in fields} == {"screen_on": True, "locked": True, "earphones": True}
            assert second.writes[0][:2] == ("rpc", "device_accept")
            assert second.writes[0][2]["p_message"]["type"] == "read_critical"
            assert second.hellos == 1


async def test_token_refreshed_before_expiry(vault, monkeypatch):
    monkeypatch.setattr(device, "REFRESH_MARGIN_SECONDS", 2)
    calls = []

    def refresh(url, key, refresh_token):
        calls.append((url, key, refresh_token))
        return session(refresh_token="r2")

    monkeypatch.setattr(hosted, "refresh", refresh)
    db = FakeDb()
    async with link(db) as port:
        first = session(exp=4)
        app = device.Device(config(port), first, on_notify=lambda state: None)
        async with running(app):
            await until(lambda: calls)
            await asyncio.sleep(
                first.expires_at + 1 - time.time()
            )  # past the first token's exp: without `auth`, device-link closes with 4001
            assert db.hellos == 1  # still the first connection
            assert calls == [(URL, "pk", "r1")]
            stored = json.loads(vault[("clark.core", "device.session")])
            assert stored == {"refresh_token": "r2", "user_id": OWNER}  # the rotated token; no access token


async def test_expired_token_is_refreshed_before_the_next_hello(vault, monkeypatch):
    """A 4001 close (the token ran out, e.g. after sleep) makes the next connection refresh first."""
    monkeypatch.setattr(hosted, "refresh", lambda url, key, refresh_token: session(refresh_token="r2"))
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(config(port), session(exp=1), on_notify=lambda state: None)
        monkeypatch.setattr(device, "REFRESH_MARGIN_SECONDS", -100)  # no refresh until device-link closes it
        async with running(app):
            await until(lambda: db.hellos == 2)
            assert app.session.refresh_token == "r2"


async def test_any_error_in_an_attempt_leads_to_a_reconnect(vault, monkeypatch):
    """An error of no listed kind (a refresh answer missing a field) ends that attempt only; a toast that fails to
    draw does not even end the connection."""
    answers = [KeyError("expires_in"), session(refresh_token="r2")]

    def refresh(url, key, refresh_token):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    failed = []

    def on_notify(state):
        failed.append(state)
        raise TypeError("toast failed")

    monkeypatch.setattr(hosted, "refresh", refresh)
    db = FakeDb(a_state(1))
    async with link(db) as port:
        app = device.Device(config(port), dataclasses.replace(session(), expires_at=0), on_notify=on_notify)
        async with running(app) as task:
            await until(lambda: failed)
            app.update({"locked": True})  # the same connection still carries what comes after
            await until(lambda: db.devices[app.config["device_id"]].get("locked"))
            assert not task.done() and db.hellos == 1 and app.session.refresh_token == "r2"


async def test_keyring_failure_keeps_the_rotated_session(vault, monkeypatch):
    """The refresh spent the old token: a refused keyring write must not lose the new one."""
    monkeypatch.setattr(hosted, "refresh", lambda url, key, refresh_token: session(refresh_token="r2"))

    def refused(service, name, value):
        raise RuntimeError("Credential Manager refused the blob")

    monkeypatch.setattr(keyring, "set_password", refused)
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(config(port), dataclasses.replace(session(), expires_at=0), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: db.hellos == 1)  # connected with the refreshed token
            assert app.session.refresh_token == "r2"


async def test_waiting_for_a_signin_survives_keyring_errors_and_408_is_retried(vault, monkeypatch, polls):
    calls = []

    def refresh(url, key, refresh_token):
        calls.append(refresh_token)
        if refresh_token == "slow" and calls.count("slow") < 2:
            raise hosted.HostedError("request_timeout", 408)  # transient: retried, not a dead token
        if refresh_token == "dead":
            raise hosted.HostedError("refresh_token_not_found", 400, gotrue=True)
        return session(refresh_token="r2")

    get = keyring.get_password
    failures = [RuntimeError("Credential Manager unavailable")]

    def flaky(service, name):
        if failures:
            raise failures.pop()
        return get(service, name)

    monkeypatch.setattr(hosted, "refresh", refresh)
    monkeypatch.setattr(keyring, "get_password", flaky)
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(
            config(port), dataclasses.replace(session(refresh_token="dead"), expires_at=0), on_notify=lambda state: None
        )
        async with running(app) as task:
            await until(lambda: calls and not failures)
            await polls(3)  # the wait hit the keyring error and kept waiting
            assert not task.done() and not failures and calls == ["dead"]
            device.save_session(session(refresh_token="slow"))
            await until(lambda: db.hellos == 1)
            assert calls == ["dead", "slow", "slow"]


def test_unreadable_stored_session_means_not_signed_in(vault):
    old = {"access_token": "a", "refresh_token": "r", "expires_at": 1, "user_id": OWNER}  # the first commit's shape
    for raw in ("{not json", json.dumps({"refresh_token": "r"}), "[1]"):  # damaged: not signed in, no crash
        vault[("clark.core", "device.session")] = raw
        assert device.load_session() is None
    vault[("clark.core", "device.session")] = json.dumps(old)  # extra keys are ignored
    assert device.load_session() == hosted.Session("", "r", 0, OWNER)


def test_stored_session_is_small(vault):
    device.save_session(hosted.Session("a" * 4000, "r" * 64, 1, OWNER))  # a long access JWT stays in memory only
    stored = vault[("clark.core", "device.session")]
    assert len(stored.encode("utf-16-le")) < 2560 // 4  # Credential Manager's blob limit, written as UTF-16
    loaded = device.load_session()
    assert (loaded.refresh_token, loaded.user_id, loaded.expires_at) == ("r" * 64, OWNER, 0)  # refreshed at start


async def test_refresh_outage_keeps_a_live_connection(vault, monkeypatch):
    """The hosted project unreachable while the token is still valid: the link stays up and the refresh is retried."""
    monkeypatch.setattr(device, "REFRESH_MARGIN_SECONDS", 3)
    calls = []

    def refresh(url, key, refresh_token):
        calls.append(refresh_token)
        raise httpx.ConnectError("hosted project unreachable")

    monkeypatch.setattr(hosted, "refresh", refresh)
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(config(port), session(exp=6), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: len(calls) >= 2)  # retried every REFRESH_RETRY_SECONDS
            assert db.hellos == 1 and app.connected  # the first connection is still up


async def test_refused_session_waits_for_a_new_signin(vault, monkeypatch, polls):
    """A refresh token the hosted project refuses (4xx) is never tried again; a 5xx is. A new sign-in resumes."""
    calls = []

    def refresh(url, key, refresh_token):
        calls.append(refresh_token)
        if refresh_token == "dead":
            raise hosted.HostedError("refresh_token_not_found", 400, gotrue=True)
        if refresh_token == "busy" and calls.count("busy") < 3:
            raise hosted.HostedError("unexpected_failure", 503)
        return session(refresh_token="r2")

    monkeypatch.setattr(hosted, "refresh", refresh)
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(
            config(port), dataclasses.replace(session(refresh_token="dead"), expires_at=0), on_notify=lambda state: None
        )
        async with running(app):
            await until(lambda: calls)
            await polls(3)
            assert calls == ["dead"] and db.hellos == 0
            device.save_session(session(refresh_token="busy"))  # the owner signs in again
            await until(lambda: db.hellos == 1)
            assert calls == ["dead", "busy", "busy", "busy"]  # the 503s were retried


async def test_non_gotrue_4xx_is_retried(vault, monkeypatch):
    """A 403 from a proxy is not a refused token: no keyring delete, retried after the reconnect wait."""
    calls = []

    def refresh(url, key, refresh_token):
        calls.append(refresh_token)
        if len(calls) < 2:
            raise hosted.HostedError("http_error", 403, gotrue=False)
        return session(refresh_token="r2")

    monkeypatch.setattr(hosted, "refresh", refresh)
    device.save_session(session())
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(config(port), dataclasses.replace(session(), expires_at=0), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: db.hellos == 1)
            assert len(calls) == 2 and keyring.get_password(*STORED) is not None


STORED = ("clark.core", "device.session")


async def test_a_removed_device_stays_removed_until_a_new_signin(vault, monkeypatch, polls):
    """device.rm closes with 4003 "removed": no hello brings the row back; the session leaves keyring (a restart
    does not bring it back either); a new sign-in resumes."""
    monkeypatch.setattr(hosted, "refresh", lambda url, key, refresh_token: session(refresh_token="r3"))
    db = FakeDb()
    async with link(db) as port:
        device.save_session(session())
        app = device.Device(config(port), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: db.hellos == 1)
            del db.devices[app.config["device_id"]]  # the row is gone
            app.update({"screen_on": True})  # device-link finds no row and closes with 4003 "removed"
            await until(lambda: STORED not in vault)
            await polls(3)
            assert db.auths == 1 and db.hellos == 1
            device.save_session(session(refresh_token="r2"))  # the owner signs this computer in again
            await until(lambda: db.hellos == 2)


async def test_another_users_session_is_not_retried(vault, polls):
    db = FakeDb()
    async with link(db, owner=str(uuid.uuid4())) as port:
        device.save_session(session())
        app = device.Device(config(port), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: STORED not in vault)
            await polls(3)
            assert db.auths == 1 and db.hellos == 0
            assert app.problem.startswith("device-link ended this device's session (not the owner)")


def test_a_stored_old_address_is_read_as_the_new_one():
    for stored, read in (
        ("wss://clark-api.aston4215.com/devices", "wss://clark.aston4215.com/devices"),
        ("ws://127.0.0.1:56330/devices", "ws://127.0.0.1:56330/devices"),
        ("wss://other.example.com/devices", "wss://other.example.com/devices"),
    ):
        device.save_config({**config(1), "url": stored})
        loaded = device.load_config()
        assert loaded and loaded["url"] == read


def test_a_stored_old_sign_in_project_is_read_as_the_new_one_with_its_key():
    stored = config(1)
    device.save_config({**stored, "hosted_url": hosted.OLD_HOSTED_URL, "publishable_key": "old"})
    loaded = device.load_config()
    assert loaded and (loaded["hosted_url"], loaded["publishable_key"]) == (hosted.HOSTED_URL, hosted.HOSTED_KEY)
    assert loaded["device_id"] == stored["device_id"]  # the device stays the same one
    device.save_config({**config(1), "hosted_url": URL, "publishable_key": "pk"})  # a project of one's own stays
    loaded = device.load_config()
    assert loaded and (loaded["hosted_url"], loaded["publishable_key"]) == (URL, "pk")


def test_urls_that_would_expose_a_token_are_refused(monkeypatch):
    for url in ("wss://clark-api.example.com/devices", "ws://127.0.0.1:56330/devices", "ws://localhost:1/devices"):
        device.check_urls(url, URL)
    for url, hosted_url in (
        ("ws://clark-api.example.com/devices", URL),
        ("ws://127.0.0.2/devices", URL),
        ("https://clark-api.example.com/devices", URL),
        ("wss://x/devices", "http://x.co"),
    ):
        with pytest.raises(ValueError):
            device.check_urls(url, hosted_url)
    device.save_config({**config(1), "url": "ws://clark-api.example.com/devices"})  # edited by hand
    with pytest.raises(ValueError):
        device.load_config()  # refused before any connection
    monkeypatch.delenv("LOCALAPPDATA")
    with pytest.raises(KeyError):
        device.config_path()  # never a path relative to the working directory


async def test_hello_carries_protocol(vault):
    seen = []

    async def handler(ws):
        seen.append(json.loads(await ws.recv()))

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: seen)
    assert seen[0]["protocol"] == PROTOCOL


async def test_welcome_with_other_id_adopted(vault, monkeypatch):
    """device-link matched this install's hardware to an older row: its id replaces the one in device.json."""
    adopted = uuid.uuid4()
    saved = []
    monkeypatch.setattr(device, "save_config", lambda config: saved.append(dict(config)))

    async def handler(ws):
        await ws.recv()
        await ws.send(Welcome(device_id=adopted).model_dump_json())
        await ws.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: app.connected or app.problem is not None)
            assert app.connected and app.problem is None
            assert app.config["device_id"] == str(adopted) and saved[-1]["device_id"] == str(adopted)


def test_hardware_id_is_read_from_the_64_bit_view(monkeypatch):
    calls = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(root, path, reserved, access):
        calls.append((root, path, access))
        return Key()

    monkeypatch.setattr(device.winreg, "OpenKey", open_key)
    monkeypatch.setattr(device.winreg, "QueryValueEx", lambda key, name: ("guid-1", 1))
    monkeypatch.setattr(device, "user_sid", lambda: "S-1-5-21-1")
    first = REAL_HARDWARE_ID()
    assert first == hashlib.sha256(b"guid-1:S-1-5-21-1").hexdigest()  # neither value leaves the PC
    assert calls == [
        (
            device.winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            device.winreg.KEY_READ | device.winreg.KEY_WOW64_64KEY,
        )
    ]
    monkeypatch.setattr(device, "user_sid", lambda: "S-1-5-21-2")  # another Windows profile on this PC
    assert REAL_HARDWARE_ID() != first

    def refused(*args):
        raise PermissionError

    monkeypatch.setattr(device.winreg, "OpenKey", refused)
    assert REAL_HARDWARE_ID() is None


async def test_hello_carries_the_hardware_id(vault, monkeypatch):
    seen = []
    monkeypatch.setattr(device, "hardware_id", lambda: "hw-1")

    async def handler(ws):
        seen.append(from_device.validate_json(await ws.recv()))

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: seen)
    assert seen[0].hardware_id == "hw-1"


async def test_welcome_matches_an_uppercase_device_id(vault):
    """A hand-edited device.json may hold the id in uppercase; the welcome carries it in canonical form."""

    async def handler(ws):
        hello = json.loads(await ws.recv())
        await ws.send(Welcome(device_id=uuid.UUID(hello["device_id"])).model_dump_json())
        await ws.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as s:
        cfg = config(s.sockets[0].getsockname()[1])
        cfg["device_id"] = cfg["device_id"].upper()
        app = device.Device(cfg, session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: app.connected or app.problem is not None)
            assert app.connected and app.problem is None


async def test_outdated_app_is_retried_and_logged_once(vault, caplog):
    hellos = []

    async def handler(ws):
        hellos.append(await ws.recv())
        await ws.close(OUTDATED, "update the app (protocol 1)")

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: len(hellos) >= 3)
    assert app.problem == "update Clark on this computer: run a newer Clark-Setup-<version>.exe"
    assert sum("update Clark" in r.message for r in caplog.records) == 1


async def test_refresher_keeps_link_on_5xx(vault, monkeypatch):
    """A 503 from the hosted project while the token still lasts: no reconnect, the retry's token is sent as auth."""
    monkeypatch.setattr(device, "REFRESH_MARGIN_SECONDS", 3)
    calls = []

    def refresh(url, key, refresh_token):
        calls.append(refresh_token)
        if len(calls) == 1:
            raise hosted.HostedError("unexpected_failure", 503)
        return session(refresh_token="r2")

    monkeypatch.setattr(hosted, "refresh", refresh)
    db = FakeDb()
    async with link(db) as port:
        app = device.Device(config(port), session(exp=6), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: db.auths >= 2)  # the hello, then an auth
            assert len(calls) == 2 and db.hellos == 1 and app.connected


async def test_voice_messages_and_frames_both_ways(vault, monkeypatch):
    """Voice messages and audio frames reach DeviceVoice; its messages and frames go up; a drop ends its talk."""
    monkeypatch.setattr(device, "RECONNECT_FIRST_SECONDS", 60)  # one connection only
    got, up, queued = [], [], []

    class Voice:
        def handle(self, message):
            got.append(message)
            queued.append(app.send_voice(TokensWanted(stt=[0], tts=[])))
            app.send_voice(BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x01\x00"))

        def frame(self, data):
            got.append(data)
            raise ValueError("a bad frame or a speaker that would not open")

        def link_lost(self):
            got.append("lost")
            raise RuntimeError("closing the microphone failed")

    async def handler(ws):
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        await ws.recv()  # the full state
        await ws.send(BinaryFrame.pack(BinaryFrame.TTS, 3, b"\x02\x00"))  # its failure must not drop the link
        await ws.send(Stop().model_dump_json())
        up.append(await ws.recv())
        up.append(await ws.recv())
        await ws.close()

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        app.voice = Voice()
        async with running(app) as task:
            await until(lambda: "lost" in got)
            assert not task.done()  # a failing link_lost does not end the app
    assert got[:3] == [BinaryFrame.pack(BinaryFrame.TTS, 3, b"\x02\x00"), Stop(), "lost"]
    assert from_device.validate_json(up[0]) == TokensWanted(stt=[0], tts=[])
    assert up[1] == BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x01\x00")
    assert queued == [True]  # connected: queued
    assert app.send_voice(Stop()) is False  # dropped while disconnected, and the caller knows


async def test_hello_names_capabilities_and_a_queue(vault, monkeypatch):
    seen = []

    async def handler(ws):
        seen.append(from_device.validate_json(await ws.recv()))

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: seen)
    assert seen[0].capabilities == ["voice", "control", "files"] and seen[0].hardware_id is None
    assert seen[0].queue == app.queue


async def test_pending_kept_until_ack(vault):
    """A queued message goes once per connection, is numbered from 1 and stays until an `Ack` of its number."""
    got, socks = [], []

    async def handler(ws):
        socks.append(ws)
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        await ws.recv()  # the full state
        while True:
            got.append(from_device.validate_json(await ws.recv()))

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: app.connected)
            app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
            app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
            await until(lambda: len(got) == 2)
            await asyncio.sleep(0.2)
            # sent once each
            assert [m.seq for m in got] == [1, 2] and [json.loads(i)["seq"] for i in app.outbox.items()] == [
                1,
                2,
            ]
            await socks[0].send(Ack(seq=1).model_dump_json())
            await until(lambda: [json.loads(i)["seq"] for i in app.outbox.items()] == [2])
            await socks[0].send(Ack(seq=5).model_dump_json())
            await until(lambda: not app.outbox.items())


async def test_pending_resent_after_reconnect(vault):
    got = []

    async def handler(ws):
        hello = from_device.validate_json(await ws.recv())
        await ws.send(Welcome(device_id=hello.device_id).model_dump_json())
        await ws.recv()
        while True:
            message = from_device.validate_json(await ws.recv())
            got.append(message)
            if len(got) == 1:
                await ws.close()  # dropped before it was acked

    async with serve(handler, "127.0.0.1", 0) as s:
        app = device.Device(config(s.sockets[0].getsockname()[1]), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: app.connected)
            app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
            await until(lambda: len(got) == 2)
    assert [m.seq for m in got] == [1, 1]


async def test_stop_callback_queues_the_stop_from_another_thread(vault):
    """Ctrl+Copilot: a key-hook thread queues an EmergencyStop(set=True, at=now) on the loop, numbered by `send`."""
    app = device.Device(config(1), session(), on_notify=lambda state: None)
    before = datetime.now(UTC)
    await asyncio.to_thread(app.stop_callback(asyncio.get_running_loop()))
    for _ in range(100):
        if app.outbox.items():
            break
        await asyncio.sleep(0.05)
    (stop,) = (EmergencyStop.model_validate_json(i) for i in app.outbox.items())
    assert (stop.type, stop.seq, stop.set) == ("emergency_stop", 1, True)
    assert before <= stop.at <= datetime.now(UTC) and app.wake.is_set()
    assert device.set_stop(7).seq == 7


async def test_restart_resends_queued_read(vault, tmp_path):
    """A tap queued before the app died goes out after a restart under the same queue id, then numbers go on."""
    box = Outbox(tmp_path / "box.json")
    first = device.Device(config(1), session(), on_notify=lambda state: None, box=box)
    first.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
    got, hellos = [], []

    async def handler(ws):
        hellos.append(from_device.validate_json(await ws.recv()))
        await ws.send(Welcome(device_id=hellos[-1].device_id).model_dump_json())
        await ws.recv()
        while True:
            got.append(from_device.validate_json(await ws.recv()))

    async with serve(handler, "127.0.0.1", 0) as s:
        # the restarted process
        app = device.Device(
            config(s.sockets[0].getsockname()[1]),
            session(),
            on_notify=lambda state: None,
            box=Outbox(tmp_path / "box.json"),
        )
        async with running(app):
            await until(lambda: got)
            app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
            await until(lambda: len(got) == 2)
    assert hellos[0].queue == box.queue and [m.seq for m in got] == [1, 2]


async def test_a_signin_to_another_main_pc_leaves_the_old_one(vault, monkeypatch):
    """The open connection ends, the new session goes only to the new address, and the old queue stays behind."""
    monkeypatch.setattr(hosted, "refresh", lambda url, key, refresh_token: session(refresh_token=refresh_token + "+"))
    a, b = FakeDb(), FakeDb()
    async with link(a) as port_a, link(b) as port_b:
        first = config(port_a)
        device.save_config(first)
        app = device.Device(dict(first), session(), on_notify=lambda state: None)
        async with running(app):
            await until(lambda: a.hellos)
            old = app.queue
            device.save_config({**first, "url": f"ws://127.0.0.1:{port_b}/devices"})
            device.save_session(session(refresh_token="new"))
            app.send(lambda seq: ReadCritical(id=CRITICAL_ID, seq=seq))
            await until(lambda: b.hellos)
            assert app.session.refresh_token == "new+" and app.queue != old
            assert (a.hellos, a.auths) == (1, 1) and not b.writes


def test_a_signin_writes_the_address_before_the_session(vault, monkeypatch):
    from clark.device import __main__ as main

    seen = []
    monkeypatch.setattr(hosted, "sign_in", lambda *a: session())
    monkeypatch.setattr(main, "register_hkey", lambda *a, **k: None)
    monkeypatch.setattr(device, "save_session", lambda s: seen.append(device.load_config()["url"]))
    main.sign_in("wss://b.example/devices", "pk", "me@example.com", "invented", "000000")
    assert seen == ["wss://b.example/devices"]
