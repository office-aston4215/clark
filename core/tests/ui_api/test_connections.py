"""The Connections page: Google sign-in through ui-api's callback and MCP servers against the real tables (marker db),
the MCP sign-in's callback on its own. Env values are sealed as the app seals them."""

import asyncio
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from keyring.errors import KeyringError, PasswordDeleteError
from mcp_types import Tool

from clark.agent import mcp_client
from clark.external import tunnel
from clark.kernel import google
from clark.protocol import seal, ui, ui_views
from clark.ui_api import connections as page
from clark.ui_api import ops, server, views
from clark.ui_api import seal as seal_key

CALLER = ops.Caller(str(uuid.uuid4()), "windows")
ECHO = str(Path(__file__).parents[1] / "agent" / "fixtures" / "echo_mcp.py")


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


@pytest.fixture
def kept(monkeypatch):
    """A fake keyring for the MCP env values and the seal key; the app's public key is `kept["public"]`."""
    store: dict[str, str] = {}
    private = seal.private_raw(X25519PrivateKey.generate())
    monkeypatch.setattr(seal_key, "opened", lambda s: seal.unseal(private, s))
    monkeypatch.setattr(mcp_client.keyring, "set_password", lambda svc, k, v: store.__setitem__(k, v))
    monkeypatch.setattr(mcp_client.keyring, "get_password", lambda svc, k: store.get(k))

    def delete(svc, k):
        if k not in store:
            raise PasswordDeleteError(k)
        del store[k]

    monkeypatch.setattr(mcp_client.keyring, "delete_password", delete)
    return store, seal.public_of(private)


@pytest.fixture
async def google_settings(db):
    keys = ("google.accounts", "google.pubsub", "fcm")
    before = {k: await db.setting(k) for k in keys}
    yield
    for k, v in before.items():
        await db.rpc("setting_set", p_key=k, p_value=v)


@pytest.mark.db
async def test_the_view_has_the_shape_the_app_was_generated_from(db):
    data = await views.VIEWS["connections"].read(db, {})
    assert ui_views.ConnectionsView.model_validate(data).model_dump(mode="json") == data


@pytest.mark.db
async def test_google_connect_comes_back_through_the_callback(db, google_settings, monkeypatch):
    email = f"t{uuid.uuid4().hex[:8]}@example.com"
    finished = []
    asked, api = [], SimpleNamespace(checked=None)
    monkeypatch.setattr(google, "api_for", lambda e: api)
    monkeypatch.setattr(
        google, "start", lambda *a: asked.append(a) or google.SignIn("https://accounts.example/x", "st-1", "v")
    )
    monkeypatch.setattr(google, "finish", lambda s, q, expect, known: finished.append((q, expect)) or email)
    monkeypatch.setattr(google, "forget", lambda e: None)
    assert (await call(db, "google.connect", pubsub=True)).data == {
        "url": "https://accounts.example/x",
        "state": "st-1",
    }
    assert await page.callback(db, "/ui/google/callback", {"state": "other", "code": "c"}) == (
        400,
        "Clark did not connect the account: state_mismatch.",
    )
    status, text = await page.callback(db, "/ui/google/callback", {"state": "st-1", "code": "c"})
    assert status == 200 and email in text and finished == [({"state": "st-1", "code": "c"}, None)]
    assert (await page.callback(db, "/ui/google/callback", {"state": "st-1", "code": "c"}))[0] == 400  # one time
    assert email in await db.setting("google.accounts") and (await db.setting("google.pubsub"))["account"] == email
    assert (await call(db, "google.wait", state="st-1")).data == {"email": email}
    assert api.checked and api.checked[1] is None  # Google just gave its tokens: no check is needed
    (shown,) = [g for g in (await views.VIEWS["connections"].read(db, {}))["google"] if g["email"] == email]
    assert shown == {
        "email": email,
        "pubsub": True,
        "fcm": False,
        "services": [],
        "checked_at": api.checked[0].isoformat(),
        "sign_in": False,
        "used_by": [],
        "triggers": [],
    }
    monkeypatch.setattr(google, "granted_scopes", lambda e: [google.FCM_SCOPE])
    assert (await call(db, "google.connect", account=email)).ok
    assert asked[-1] == (True, True, email)  # its Pub/Sub role and the scope it has are asked for again
    assert (await call(db, "google.connect", account="nobody@example.com")).code == "not_found"
    assert (await call(db, "google.rm", email=email)).ok
    assert email not in await db.setting("google.accounts") and (await db.setting("google.pubsub"))["account"] is None
    assert (await call(db, "google.rm", email=email)).code == "not_found"


@pytest.mark.db
async def test_mcp_add_edit_rm_keeps_env_values_out_of_the_row(db, kept):
    store, public = kept
    name = f"t{uuid.uuid4().hex[:8]}"
    secret = {"sealed": seal.seal(public, "s3cret-value")}
    try:
        out = await call(db, "mcp.add", name=name, stdio="python", args=["-m", "srv"], env={"TOKEN": secret})
        assert out.ok, out
        (row,) = await db.select("mcp_servers", name=name)
        assert row["args"] == ["-m", "srv"] and row["env_keys"] == ["TOKEN"] and "s3cret" not in json.dumps(row)
        assert store == {f"mcp.{name}.env.TOKEN": "s3cret-value"}
        assert (await call(db, "mcp.add", name=name, http="https://x.example/mcp")).code == "refused"
        assert (await call(db, "mcp.add", name="Bad Name", stdio="x")).code == "invalid"
        assert (await call(db, "mcp.add", name=name + "x", stdio="x", env={"1A": secret})).code == "invalid"
        assert (await call(db, "mcp.edit", name=name, enabled=False)).ok
        assert (await db.select("mcp_servers", name=name))[0]["enabled"] is False
        assert (await call(db, "mcp.edit", name=name)).code == "invalid"
        server = next(s for s in (await views.VIEWS["connections"].read(db, {}))["mcp"] if s["name"] == name)
        assert server["where"] == "python" and server["env_keys"] == ["TOKEN"] and server["pinned"] == 0
        assert server["used_by"] == [] and server["tools"] == []
        assert (await call(db, "mcp.rm", name=name)).ok and store == {}
    finally:
        await db.delete("mcp_servers", name=name)


@pytest.mark.db
async def test_mcp_edit_env_is_the_whole_set(db, kept, monkeypatch):
    store, public = kept
    name = f"t{uuid.uuid4().hex[:8]}"
    one, two = ({"sealed": seal.seal(public, v)} for v in ("v-one", "v-two"))
    try:
        assert (await call(db, "mcp.add", name=name, stdio="x", env={"A": one, "B": one})).ok
        assert (await call(db, "mcp.edit", name=name, args=["-v"])).ok  # no `env`: unchanged
        assert (await db.select("mcp_servers", name=name))[0]["env_keys"] == ["A", "B"]
        assert (await call(db, "mcp.edit", name=name, env={"B": None, "C": two})).ok
        assert (await db.select("mcp_servers", name=name))[0]["env_keys"] == ["B", "C"]
        assert store == {f"mcp.{name}.env.B": "v-one", f"mcp.{name}.env.C": "v-two"}
        for env, word in (({"B": None, "MY-KEY": two}, "'MY-KEY' is not a key name"), ({"B": None, "D": None}, "D")):
            out = await call(db, "mcp.edit", name=name, env=env)
            assert out.code == "invalid" and word in out.message
        for pasted in ("NOTION_TOKEN=s3cret", "=s3cret"):
            out = await call(db, "mcp.edit", name=name, env={pasted: two})
            assert out.code == "invalid" and "s3cret" not in out.message
        assert (await db.select("mcp_servers", name=name))[0]["env_keys"] == ["B", "C"]
        assert store == {f"mcp.{name}.env.B": "v-one", f"mcp.{name}.env.C": "v-two"}

        def locked(*_):
            raise KeyringError("locked")

        with monkeypatch.context() as m:  # the edit is saved: a failed cleanup does not call it failed
            m.setattr(mcp_client, "forget_env", locked)
            assert (await call(db, "mcp.edit", name=name, env={"B": None})).ok
        assert (await db.select("mcp_servers", name=name))[0]["env_keys"] == ["B"]
        assert (await call(db, "mcp.edit", name=name, env={})).ok
        assert store == {f"mcp.{name}.env.C": "v-two"}  # what the failed cleanup left behind
    finally:
        await db.delete("mcp_servers", name=name)


@pytest.mark.db
async def test_mcp_test_and_pin(db, kept):
    name = f"t{uuid.uuid4().hex[:8]}"
    try:
        assert (await call(db, "mcp.add", name=name, stdio=sys.executable, args=[ECHO])).ok
        tested = (await call(db, "mcp.test", name=name)).data
        assert {(t["name"], t["state"]) for t in tested["tools"]} >= {("echo", "new"), ("ping", "new")}
        hashes = {t["name"]: t["hash"] for t in tested["tools"]}
        assert (
            tested["at"] and (await call(db, "mcp.pin", name=name, tools={"echo": hashes["echo"]})).data["pinned"] == 1
        )
        assert (await call(db, "mcp.pin", name=name, tools={"nope": "0" * 64})).code == "not_found"
        # it changed after the owner looked
        moved = await call(db, "mcp.pin", name=name, tools={**hashes, "ping": "0" * 64})
        assert moved.code == "refused" and "ping" in moved.message and "echo" not in moved.message
        assert (await call(db, "mcp.pin", name=name)).code == "invalid"  # nothing was seen
        stale = {"hash": "0" * 64, "description": "old words"}
        (row,) = await db.select("mcp_servers", name=name)
        await db.update("mcp_servers", {"tool_pins": {"echo": stale}}, id=row["id"])
        tools = {t["name"]: t for t in (await call(db, "mcp.test", name=name)).data["tools"]}
        assert (tools["echo"]["state"], tools["echo"]["was"], tools["echo"]["changed"]) == (
            "changed",
            "old words",
            ["description", "definition"],
        )
        assert (await call(db, "mcp.pin", name=name, tools=hashes)).ok
        after = (await call(db, "mcp.test", name=name)).data["tools"]
        assert all(t["state"] == "pinned" and t["was"] is None and t["definition"] for t in after)
        (row,) = await db.select("mcp_servers", name=name)
        assert row["tool_pins"]["echo"]["definition"] == next(t["definition"] for t in after if t["name"] == "echo")
        shown = next(s for s in (await views.VIEWS["connections"].read(db, {}))["mcp"] if s["name"] == name)
        assert [t["name"] for t in shown["tools"]] == sorted(hashes)
    finally:
        await db.delete("mcp_servers", name=name)


async def test_the_mcp_callback_answers_only_a_pending_state():
    got = asyncio.get_running_loop().create_future()
    page._mcp["st-2"] = (float("inf"), got)
    try:
        assert (await page.callback(None, "/ui/mcp/callback", {"state": "other", "code": "c"}))[0] == 400
        assert (await page.callback(None, "/ui/mcp/callback", {"state": "st-2"}))[0] == 400
        assert (await page.callback(None, "/ui/mcp/callback", {"state": "st-2", "code": "c"}))[0] == 200
        assert got.result().code == "c"
        assert (await page.callback(None, "/ui/mcp/callback", {"state": "st-2", "code": "c"}))[0] == 400  # done
    finally:
        page._mcp.pop("st-2", None)


def test_the_redirect_uris_are_the_tunnel_callbacks():
    assert google.REDIRECT.endswith(page.CALLBACKS[0]) and mcp_client.MCP_REDIRECT.endswith(page.CALLBACKS[1])


@pytest.mark.parametrize("url", ["http://mcp.notion.com/mcp", "http://10.0.0.5:8080/mcp", "HTTP://MCP.Example/mcp"])
def test_a_remote_mcp_server_is_not_added_over_http(url):
    """Its sign-in and tokens would travel in the clear, and such a server answers with a redirect to https, which the
    connector does not follow: the owner is told to use https rather than having the address changed for them."""
    with pytest.raises(ops.OpError) as refused:
        page._columns(page.Server(name="s", http=url))
    assert refused.value.code == "invalid" and "Use https://" in refused.value.message


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8080/mcp", "http://127.0.0.1:8080/mcp", "http://[::1]:8080/mcp", "https://mcp.notion.com/mcp"],
)
def test_a_server_on_this_machine_or_on_https_is_added_as_given(url):
    assert page._columns(page.Server(name="s", http=url)) == {
        "transport": "http",
        "url": url,
        "command": None,
        "args": [],
    }


@pytest.fixture(autouse=True)
def reachable(monkeypatch):
    monkeypatch.setattr(tunnel, "is_set_up", lambda: True)


async def test_a_sign_in_that_comes_back_through_the_tunnel_needs_one(monkeypatch):
    """Without it the callback address is still the owner's: the sign-in would end on another person's Main PC."""

    async def listed(row, signing):
        return {"sign_in": "https://sign.in/a"}

    async def row(db, name):
        return {"name": name}

    monkeypatch.setattr(tunnel, "is_set_up", lambda: False)
    monkeypatch.setattr(page, "_listed", listed)
    monkeypatch.setattr(page, "_row", row)
    for out in (await call(Settings(), "google.connect"), await call(None, "mcp.test", name="x")):
        assert out.code == "refused" and "Remote access is not set up" in out.message


class Settings:
    """The settings `google.connect` reads."""

    def __init__(self, **values):
        self.values = {"google.accounts": [], "google.pubsub": {"account": None}, "fcm": {"account": None}} | values

    async def setting(self, key):
        return self.values[key]

    def invalidate_settings(self):
        pass  # nothing is cached here

    async def update(self, table, values, *, key):
        self.values[key] = values["value"]


async def test_the_pubsub_project_is_checked_and_the_rest_is_kept():
    pubsub = {"account": None, "project": "", "topic": "t"}
    db = Settings(**{"google.pubsub": pubsub})
    for bad in ("", "short", "Upper-case", "1-starts-with-a-digit", "ends-with-a-dash-", "a" * 31, "my-project\n"):
        assert (await call(db, "google.pubsub_project", project=bad)).code == "invalid", bad
    assert db.values["google.pubsub"] == pubsub
    assert (await call(db, "google.pubsub_project", project="my-project-1")).ok
    assert db.values["google.pubsub"] == {**pubsub, "project": "my-project-1"}


async def test_new_mail_waits_for_a_project():
    db = Settings(**{"google.pubsub": {"account": None, "project": ""}})
    out = await call(db, "google.connect", pubsub=True)
    assert out.code == "invalid" and "project ID" in out.message


@pytest.mark.db
async def test_the_view_tells_the_project_and_whether_pushes_need_no_account(db, google_settings, monkeypatch):
    key, real = ["k"], page.keyring.get_password
    monkeypatch.setattr(page.keyring, "get_password", lambda s, name: key[0] if name == "push.key" else real(s, name))
    pubsub, fcm = await db.setting("google.pubsub"), await db.setting("fcm")

    async def shown(account):
        await db.rpc("setting_set", p_key="fcm", p_value={**fcm, "account": account})
        db.invalidate_settings()
        return await views.VIEWS["connections"].read(db, {})

    assert (await shown(None))["pubsub_project"] == pubsub["project"]
    assert (await shown(None))["push_ready"] is True
    assert (await shown("me@example.com"))["push_ready"] is False  # its own account sends
    key[0] = None
    assert (await shown(None))["push_ready"] is False


async def test_a_reconnect_asks_for_the_scopes_of_the_accounts_roles(monkeypatch):
    asked = []
    monkeypatch.setattr(
        google, "start", lambda *a: asked.append(a) or google.SignIn("https://accounts.example/x", "st-5", "v")
    )
    monkeypatch.setattr(google, "granted_scopes", lambda e: [])  # its entry is gone, or from before scopes were kept
    db = Settings(
        **{
            "google.accounts": ["a@x.com", "b@x.com"],
            "google.pubsub": {"account": "a@x.com"},
            "fcm": {"account": "b@x.com"},
        }
    )
    try:
        for account in ("a@x.com", "b@x.com"):
            assert (await call(db, "google.connect", account=account)).ok
        assert (await call(Settings(), "google.connect")).ok  # no account, and no role has one
    finally:
        page._google.clear()
    assert asked == [(True, False, "a@x.com"), (False, True, "b@x.com"), (False, False, None)]


async def test_a_sign_in_that_is_over_reaches_the_view(monkeypatch):
    api = SimpleNamespace(checked=(datetime.now(UTC), "invalid_grant"))
    monkeypatch.setattr(google, "api_for", lambda e: api)
    monkeypatch.setattr(google, "granted_scopes", lambda e: [])
    assert (await page._account("a@x.com", None, None, [], [])).sign_in is True


async def test_a_check_that_raises_is_tried_again(monkeypatch):
    tried = []

    async def check():
        tried.append(1)
        raise OSError("offline")

    monkeypatch.setattr(google, "api_for", lambda e: SimpleNamespace(checked=None, check=check))
    monkeypatch.setattr(google, "granted_scopes", lambda e: [])
    for n in (1, 2):
        account = await page._account("a@x.com", None, None, [], [])
        await asyncio.gather(*page._checks.values())
        assert len(tried) == n and page._checks == {} and account.checked_at is None and not account.sign_in


async def test_the_callback_says_that_another_account_signed_in(monkeypatch):
    def finish(sign_in, query, expect, known):
        raise google.GoogleError("another_account")

    monkeypatch.setattr(google, "finish", finish)
    page._google["st-6"] = (float("inf"), (google.SignIn("u", "st-6", "v"), False, False, "a@x.com"))
    status, text = await page.callback(None, "/ui/google/callback", {"state": "st-6", "code": "c"})
    assert status == 400 and "not the account you chose to reconnect" in text and "st-6" not in page._google


async def test_adding_a_connected_account_changes_nothing_and_says_where_to_renew_it(monkeypatch):
    def finish(sign_in, query, expect, known):
        assert (expect, known) == (None, ["me@example.com"])
        raise google.AlreadyConnected("me@example.com")

    monkeypatch.setattr(google, "finish", finish)
    page._google["st-9"] = (float("inf"), (google.SignIn("u", "st-9", "v"), True, True, None))
    page._ended["st-9"] = (float("inf"), asyncio.get_running_loop().create_future())
    words = "me@example.com is connected already. Sign in on its own page to renew it."
    try:  # `Settings` cannot be written: a change would raise
        db = Settings(**{"google.accounts": ["me@example.com"]})
        assert await page.callback(db, "/ui/google/callback", {"state": "st-9", "code": "c"}) == (400, words)
        out = await call(None, "google.wait", state="st-9")
        assert out.code == "refused" and out.message == words
    finally:
        page._ended.clear()


async def test_a_reconnect_is_not_refused_as_connected(monkeypatch):
    seen = []
    monkeypatch.setattr(google, "finish", lambda s, q, expect, known: seen.append((expect, known)) or expect)
    monkeypatch.setattr(google, "api_for", lambda e: SimpleNamespace())
    page._google["st-10"] = (float("inf"), (google.SignIn("u", "st-10", "v"), False, False, "me@example.com"))
    db = Settings(**{"google.accounts": ["me@example.com"]})
    assert (await page.callback(db, "/ui/google/callback", {"state": "st-10", "code": "c"}))[0] == 200
    assert seen == [("me@example.com", [])]


async def test_an_add_the_keyring_refuses_leaves_no_value_behind(kept, monkeypatch):
    store, public = kept

    def put(svc, key, value):
        if key.endswith(".B"):
            raise KeyringError("locked")
        store[key] = value

    class Empty:
        async def select(self, table, **kw):
            return []

    monkeypatch.setattr(mcp_client.keyring, "set_password", put)
    sealed = {"sealed": seal.seal(public, "v")}
    out = await call(Empty(), "mcp.add", name="t-half", stdio="x", env={"A": sealed, "B": sealed})
    assert out.code == "failed" and "keyring refused" in out.message and store == {}


async def test_the_app_hears_how_a_google_sign_in_ended(monkeypatch):
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.01)

    async def done(db, query):
        if query["code"] == "bad":
            raise google.GoogleError("another_account")
        return "me@example.com"

    monkeypatch.setattr(page, "_google_done", done)
    for state in ("st-3", "st-4"):
        page._ended[state] = (float("inf"), asyncio.get_running_loop().create_future())
    try:
        assert (await call(None, "google.wait", state="st-3")).data == {"waiting": True}
        assert (await page.callback(None, "/ui/google/callback", {"state": "st-3", "code": "c"}))[0] == 200
        for _ in range(2):  # a lost connection asks twice
            assert (await call(None, "google.wait", state="st-3")).data == {"email": "me@example.com"}
        status, text = await page.callback(None, "/ui/google/callback", {"state": "st-4", "code": "bad"})
        out = await call(None, "google.wait", state="st-4")
        assert status == 400 and out.code == "refused" and out.message == text and "not the account" in text
        assert (await call(None, "google.wait", state="gone")).code == "refused"
    finally:
        page._ended.clear()


async def test_a_sign_in_can_be_opened_again_and_waited_for(monkeypatch):
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.05)
    signed = asyncio.Event()

    async def listing(row, on_url):
        on_url("https://sign.in/1")
        await signed.wait()
        return ["tool"]

    monkeypatch.setattr(page, "_listing", listing)
    row = {"name": "t-sign"}
    assert await page._listed(row) == await page._listed(row) == {"sign_in": "https://sign.in/1"}
    assert await page._listed(row, signing=True) == {"waiting": True}
    signed.set()
    assert await page._listed(row, signing=True) == {"tools": ["tool"]}
    await asyncio.sleep(0)
    assert "t-sign" not in page._listings and "t-sign" not in page._urls


def test_the_accepted_tools_are_read_from_their_pins():
    pins = {
        "b": {"hash": "2", "description": "\n  Reads b.\nMore."},
        "a": {"hash": "1", "description": ""},
        "c\u202e\nd": {"hash": "3", "description": "\r\n\u202eReads\x07 c\u200b.\r\nMore."},
    }
    assert [(t.name, t.about) for t in page._tools(pins)] == [
        ("a", ""),
        ("b", "Reads b."),
        ("c\\u{202e}\\u{a}d", "\\u{202e}Reads\\u{7} c\\u{200b}."),
    ]
    assert page._tools(None) == []


@pytest.mark.db
async def test_a_new_address_forgets_the_old_ones_sign_in(db, kept):
    store, _ = kept
    name = f"t{uuid.uuid4().hex[:8]}"
    tokens = f"mcp.{name}.oauth.tokens"
    try:
        assert (await call(db, "mcp.add", name=name, http="https://one.example/mcp")).ok
        store[tokens] = "{}"
        assert (await call(db, "mcp.edit", name=name, enabled=False)).ok and tokens in store
        assert (await call(db, "mcp.edit", name=name, http="https://one.example/mcp")).ok and tokens in store
        assert (await call(db, "mcp.edit", name=name, http="https://two.example/mcp")).ok and tokens not in store
    finally:
        await db.delete("mcp_servers", name=name)


@pytest.mark.db
async def test_removing_a_server_takes_its_name_out_of_every_agents_permissions(db, kept):
    """An orphan name there grants nothing and makes every run of the Agent log a warning; turning the server off
    keeps the permission, so it comes back without a re-grant."""
    name, other = (f"t{uuid.uuid4().hex[:8]}" for _ in range(2))
    slug = f"t{uuid.uuid4().hex[:8]}"
    agent = None
    try:
        assert (await call(db, "mcp.add", name=name, stdio="x")).ok
        assert (await call(db, "mcp.add", name=other, stdio="x")).ok
        agent = await db.insert(
            "agents", {"slug": slug, "name": slug, "permissions": {"mcp": [other, name], "web": True}}
        )
        assert (await call(db, "mcp.edit", name=name, enabled=False)).ok
        assert (await db.select("agents", id=agent["id"]))[0]["permissions"]["mcp"] == [other, name]
        assert (await call(db, "mcp.rm", name=name)).ok
        left = (await db.select("agents", id=agent["id"]))[0]["permissions"]
        assert left == {"mcp": [other], "web": True}
    finally:
        if agent:
            await db.delete("agents", id=agent["id"])
        for left_over in (name, other):
            await db.delete("mcp_servers", name=left_over)


async def test_the_view_names_the_triggers_of_an_account(monkeypatch):
    monkeypatch.setattr(google, "api_for", lambda e: SimpleNamespace(checked=(datetime.now(UTC), None)))
    monkeypatch.setattr(google, "granted_scopes", lambda e: [])
    agents = [{"id": "1", "slug": "core", "permissions": {}}, {"id": "2", "slug": "mail", "permissions": {}}]
    triggers = [
        {"agent_id": "2", "kind": "gmail", "spec": {"account": "a@x.com"}},
        {"agent_id": "1", "kind": "cron", "spec": {}},
        {"agent_id": "1", "kind": "calendar", "spec": {"account": "b@x.com"}},
    ]
    shown = await page._account("a@x.com", None, None, agents, triggers)
    assert [(t.agent, t.kind) for t in shown.triggers] == [("mail", "gmail")]


async def test_a_sign_in_that_breaks_or_comes_twice_is_told_right(monkeypatch):
    """The browser may load the redirect twice: the second one never ends the sign-in the first is finishing."""
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.01)
    going, finish = asyncio.Event(), asyncio.Event()

    async def accounts(db):
        going.set()
        await finish.wait()
        raise OSError("s3cret")

    monkeypatch.setattr(google, "finish", lambda s, q, expect, known: "me@example.com")
    monkeypatch.setattr(google, "api_for", lambda e: SimpleNamespace())
    monkeypatch.setattr(google, "accounts", accounts)
    page._google["st-7"] = (float("inf"), (google.SignIn("u", "st-7", "v"), False, False, None))
    page._ended["st-7"] = (float("inf"), asyncio.get_running_loop().create_future())
    query = {"state": "st-7", "code": "c"}
    try:
        first = asyncio.create_task(page.callback(None, "/ui/google/callback", query))
        await going.wait()
        assert (await page.callback(None, "/ui/google/callback", query))[0] == 400
        assert (await call(None, "google.wait", state="st-7")).data == {"waiting": True}
        finish.set()
        with pytest.raises(OSError):
            await first
        out = await call(None, "google.wait", state="st-7")
        assert out.code == "failed" and "s3cret" not in out.message
    finally:
        page._ended.clear()


async def test_a_sign_in_that_ends_late_can_still_be_asked_for(monkeypatch):
    """The redirect comes just in time, and the time ends while Clark still talks to Google."""

    def finish(sign_in, query, expect, known):
        time.sleep(0.1)
        return "me@example.com"

    monkeypatch.setattr(google, "finish", finish)
    monkeypatch.setattr(google, "api_for", lambda e: SimpleNamespace())
    until = time.monotonic() + 0.05
    page._google["st-8"] = (until, (google.SignIn("u", "st-8", "v"), False, False, None))
    page._ended["st-8"] = (until, asyncio.get_running_loop().create_future())
    try:
        finishing = asyncio.create_task(
            page.callback(
                Settings(**{"google.accounts": ["me@example.com"]}),
                "/ui/google/callback",
                {"state": "st-8", "code": "c"},
            )
        )
        await asyncio.sleep(0.07)
        page._live(page._ended)  # another sign-in starts
        await finishing
        assert (await call(None, "google.wait", state="st-8")).data == {"email": "me@example.com"}
    finally:
        page._ended.clear()


async def test_a_listing_ended_by_a_change_answers_who_waits(monkeypatch):
    async def listing(row, on_url):
        on_url("https://sign.in/1")
        await asyncio.Event().wait()

    monkeypatch.setattr(page, "_listing", listing)
    assert "sign_in" in await page._listed({"name": "t-stop"})
    task = page._listings["t-stop"]
    waits = asyncio.create_task(page._listed({"name": "t-stop"}, signing=True))
    await asyncio.sleep(0)
    page._stop_listing("t-stop")
    with pytest.raises(ops.OpError, match="was stopped"):
        await waits
    await asyncio.sleep(0)
    assert task.cancelled() and "t-stop" not in page._listings and "t-stop" not in page._urls


async def test_a_second_test_hears_of_the_sign_in_the_first_one_started(monkeypatch):
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.05)
    ask = asyncio.Event()

    async def listing(row, on_url):
        await ask.wait()
        on_url("https://sign.in/2")
        await asyncio.Event().wait()

    monkeypatch.setattr(page, "_listing", listing)
    row = {"name": "t-two"}
    both = [asyncio.create_task(page._listed(row)) for _ in range(2)]
    await asyncio.sleep(0)
    ask.set()
    try:
        assert await asyncio.gather(*both) == [{"sign_in": "https://sign.in/2"}] * 2
    finally:
        page._stop_listing("t-two")


@pytest.mark.parametrize(
    ("end", "words"),
    [("refuse", "The server refused the sign-in: access_denied."), ("wait", "The sign-in was not finished in time.")],
)
async def test_a_sign_in_that_fails_says_why(monkeypatch, end, words):
    """Through a fake of what the SDK does with the redirect and the callback; its errors arrive in groups."""

    async def connect(stack, row, handler, redirect, callback):
        await redirect("https://sign.in/3?state=st-9")
        try:
            await callback()
        except ops.OpError as e:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [e]) from None

    monkeypatch.setattr(mcp_client, "connect", connect)
    monkeypatch.setattr(page, "SIGNIN_SECONDS", 600 if end == "refuse" else 0.05)
    row = {"name": "t-why", "transport": "http"}
    assert await page._listed(row) == {"sign_in": "https://sign.in/3?state=st-9"}
    waits = asyncio.create_task(page._listed(row, signing=True))
    await asyncio.sleep(0)
    if end == "refuse":
        await page.callback(None, "/ui/mcp/callback", {"state": "st-9", "error": "access_denied"})
    with pytest.raises(ops.OpError) as e:
        await waits
    assert e.value.message == words and "st-9" not in page._mcp


async def test_a_used_sign_in_url_is_not_given_again(monkeypatch):
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.05)

    async def connect(stack, row, handler, redirect, callback):
        await redirect("https://sign.in/4?state=st-10")
        await callback()
        await asyncio.Event().wait()  # signed in; the server is slow to list

    monkeypatch.setattr(mcp_client, "connect", connect)
    row = {"name": "t-used", "transport": "http"}
    try:
        assert "sign_in" in await page._listed(row)
        assert (await page.callback(None, "/ui/mcp/callback", {"state": "st-10", "code": "c"}))[0] == 200
        assert await page._listed(row) == {"waiting": True}
    finally:
        page._stop_listing("t-used")


BASE = {"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"a": {"type": "string"}}}}


@pytest.mark.parametrize(
    ("change", "part", "gone", "came"),
    [
        (
            {"inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}}}},
            "inputs",
            'Input "a": {"type": "string"}',
            'Input "a": {"type": "integer"}',
        ),
        (
            {"annotations": {"readOnlyHint": True}},
            "hints",
            'Hints: {"readOnlyHint": false}',
            'Hints: {"readOnlyHint": true}',
        ),
        (
            {"outputSchema": {"type": "object", "properties": {}}},
            "outputs",
            'Output: {"type": "object"}',
            'Output: {"properties": {}, "type": "object"}',
        ),
    ],
)
async def test_mcp_test_shows_the_whole_definition_of_a_changed_tool(monkeypatch, change, part, gone, came):
    base = BASE | {"annotations": {"readOnlyHint": False}, "outputSchema": {"type": "object"}}
    pinned, now = Tool.model_validate(base), Tool.model_validate(base | change)
    pins = {"t": mcp_client.tool_pin(pinned)}

    async def row(db, name):
        return {"name": name, "tool_pins": pins}

    async def listed(row, signing=False):
        return {"tools": [now]}

    monkeypatch.setattr(page, "_row", row)
    monkeypatch.setattr(page, "_listed", listed)
    (tool,) = (await call(None, "mcp.test", name="x")).data["tools"]
    assert tool["changed"] == [part] and tool["now"] == "d"
    assert (set(tool["was"]) - set(tool["definition"]), set(tool["definition"]) - set(tool["was"])) == ({gone}, {came})
    del pins["t"]["definition"]  # pinned before the definition was kept: the description only, as text
    (tool,) = (await call(None, "mcp.test", name="x")).data["tools"]
    assert tool["changed"] == [part] and tool["was"] == "d" and came in tool["definition"]


async def test_a_stopped_listing_leaves_no_url_behind(monkeypatch):
    """The SDK's own tasks end a little after the listing is cancelled, and one may still ask for a sign-in."""
    asks = []

    async def listing(row, on_url):
        asks.append(on_url)
        await asyncio.Event().wait()

    monkeypatch.setattr(page, "_listing", listing)
    waits = asyncio.create_task(page._listed({"name": "t-late"}))
    while not asks:
        await asyncio.sleep(0)
    page._stop_listing("t-late")
    asks[0]("https://old.example/authorize")
    assert "t-late" not in page._urls
    await asyncio.gather(waits, return_exceptions=True)


async def test_mcp_test_hides_no_character_of_a_description(monkeypatch):
    new = Tool.model_validate(BASE | {"name": "new", "description": "Reads.\nThen\u200b\U000e0041 C:\\x"})
    old = Tool.model_validate(BASE | {"name": "old", "description": "now"})
    pins = {"old": {"hash": "0" * 64, "description": "was\u3164\nmore"}}

    async def row(db, name):
        return {"name": name, "tool_pins": pins}

    async def listed(row, signing=False):
        return {"tools": [new, old]}

    monkeypatch.setattr(page, "_row", row)
    monkeypatch.setattr(page, "_listed", listed)
    first, second = (await call(None, "mcp.test", name="x")).data["tools"]
    assert (first["state"], first["now"], first["was"]) == ("new", "Reads.\nThen\\u{200b}\\u{e0041} C:\\\\x", None)
    assert (second["state"], second["now"], second["was"]) == ("changed", "now", "was\\u{3164}\nmore")


async def test_a_second_sign_in_of_one_listing_reaches_who_waits(monkeypatch):
    """A server may ask for more rights after the first sign-in. The URL the owner has open is not told again."""
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.05)
    ask = asyncio.Event()

    async def connect(stack, row, handler, redirect, callback):
        await redirect("https://sign.in/a?state=st-11")
        await callback()
        await ask.wait()
        for state in ("st-12", "st-13"):
            await redirect(f"https://sign.in/b?state={state}")
            await callback()
        raise OSError("no")

    async def signed(state):
        assert (await page.callback(None, "/ui/mcp/callback", {"state": state, "code": "c"}))[0] == 200

    monkeypatch.setattr(mcp_client, "connect", connect)
    row = {"name": "t-more", "transport": "http"}
    second = {"sign_in": "https://sign.in/b?state=st-12"}
    try:
        assert await page._listed(row) == {"sign_in": "https://sign.in/a?state=st-11"}
        assert await page._listed(row, signing=True) == {"waiting": True}  # the owner has it open
        await signed("st-11")
        waits = [asyncio.create_task(page._listed(row, signing=True)) for _ in range(2)]
        await asyncio.sleep(0)
        ask.set()
        assert await asyncio.gather(*waits) == [second, second]
        assert await page._listed(row, signing=True) == {"waiting": True}
        await signed("st-12")
        await asyncio.sleep(0.02)  # it asks again while no call waits
        assert await page._listed(row, signing=True) == {"sign_in": "https://sign.in/b?state=st-13"}
        assert await page._listed(row, signing=True) == {"waiting": True}
    finally:
        page._stop_listing("t-more")


async def test_an_answer_that_only_waits_wakes_no_view(monkeypatch):
    async def run(db, call, caller):
        return ui.Outcome(request=call.request, ok=True, data=answers.pop(0))

    async def send(ws, message):
        pass

    monkeypatch.setattr(ops, "run", run)
    monkeypatch.setattr(server, "_send", send)
    answers = [{"waiting": True}, {"email": "me@example.com"}]
    api, wake = server.Api(None), asyncio.Event()
    api.wakes["settings"].add(wake)
    asked = ui.Call(request=uuid.uuid4(), op="google.wait", args={"state": "s"})
    await api._call(None, asked, CALLER)
    assert not wake.is_set()
    await api._call(None, asked, CALLER)
    assert wake.is_set()


class Servers:
    """`mcp_servers` in memory."""

    def __init__(self):
        self.rows: list[dict] = []

    async def select(self, table, **kw):
        return [r for r in self.rows if r["name"] == kw["name"]] if table == "mcp_servers" else []

    async def insert(self, table, row):
        self.rows.append({"id": len(self.rows), "enabled": True, "url": None, "command": None, "args": [], **row})

    async def update(self, table, values, id):
        next(r for r in self.rows if r["id"] == id).update(values)


async def test_an_access_token_is_kept_in_the_keyring_only_and_ends_with_its_address(kept):
    store, public = kept
    db, url, entry = Servers(), "https://one.example/mcp", "mcp.t.token"

    def sealed(text):
        return {"sealed": seal.seal(public, text)}

    assert (await call(db, "mcp.add", name="t", http=url, sign_in={"token": sealed(" t0k-s3cret\n")})).ok
    assert "s3cret" not in json.dumps(db.rows) and page._credential(db.rows[0]) == "token"
    assert json.loads(store[entry]).items() >= {"token": "t0k-s3cret", "server_url": url}.items()
    assert (await call(db, "mcp.edit", name="t", enabled=False)).ok and entry in store
    for bad, word in (
        ({"token": sealed("two s3cret words")}, "a space"),
        ({}, "Give an access token"),
        ({"client_id": "a"}, "both"),
        ({"token": sealed("s3cret"), "client_id": "a"}, "Give an access token"),
    ):
        out = await call(db, "mcp.edit", name="t", sign_in=bad)
        assert out.code == "invalid" and word in out.message and "s3cret" not in out.message
    assert json.loads(store[entry])["token"] == "t0k-s3cret"  # a refused one changes nothing
    client = {"client_id": "my-app", "client_secret": sealed("cl-s3cret")}
    assert (await call(db, "mcp.edit", name="t", sign_in=client)).ok
    assert set(store) == {"mcp.t.oauth.client", "mcp.t.sign_in"} and page._credential(db.rows[0]) == "client"
    assert (await call(db, "mcp.edit", name="t", http="https://two.example/mcp")).ok
    assert set(store) == {"mcp.t.sign_in"}  # the generation, no secret
    assert (await call(db, "mcp.edit", name="t", http=url, sign_in={"token": sealed("new")})).ok
    assert json.loads(store[entry])["token"] == "new"
    assert (await call(db, "mcp.edit", name="t", sign_in=None)).ok and set(store) == {"mcp.t.sign_in"}
    assert "s3cret" not in json.dumps(db.rows)
    assert (await call(db, "mcp.add", name="slack", http="https://mcp.slack.com/mcp", sign_in=client)).ok
    pinned = json.loads(store["mcp.slack.oauth.client"])["token_endpoint"]
    assert pinned == "https://slack.com/api/oauth.v2.user.access"  # not what the server's metadata names
    out = await call(db, "mcp.add", name="u", stdio="x", sign_in={"token": sealed("s3cret")})
    assert out.code == "invalid" and len(db.rows) == 2


def project(folder, name):
    folder.mkdir()
    (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n', encoding="utf-8")
    return str(folder)


@pytest.fixture
def uv(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "uv.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setenv("PATH", f"relative;{exe.parent}")
    return str(exe)


async def test_a_local_service_is_added_by_its_project_folder(tmp_path, uv, kept):
    db = Servers()
    folder = project(tmp_path / "my dooray", "dooray-mcp")
    assert (await call(db, "mcp.add", name="dooray", service="dooray", folder=folder)).ok
    (row,) = db.rows
    assert (row["transport"], row["command"]) == ("stdio", uv) and row["tool_pins"] == {}
    assert row["args"] == ["--directory", folder, "run", "--quiet", "dooray-mcp"]
    for bad, word in (
        ("dooray-mcp", "full path"),
        (r"\\server\share\dooray-mcp", "full path"),
        (str(tmp_path / "none"), "no folder"),
        (str(tmp_path / "bin"), "is not the dooray-mcp project"),
        (project(tmp_path / "other", "kakaotalk-mcp"), "is not the dooray-mcp project"),
    ):
        out = await call(db, "mcp.edit", name="dooray", service="dooray", folder=bad)
        assert not out.ok and word in out.message, (bad, out)
    assert (await call(db, "mcp.add", name="x", service="notion", folder=folder)).code == "invalid"
    assert (await call(db, "mcp.add", name="x", service="dooray")).code == "invalid"
    assert (await call(db, "mcp.add", name="x", service="dooray", folder=folder, stdio="cmd")).code == "invalid"


def test_uv_that_is_missing_is_said(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(page.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(page.winreg, "QueryValueEx", lambda *a: (str(tmp_path), 1))
    with pytest.raises(ops.OpError, match="uv.exe was not found"):
        page._uv()
    (tmp_path / "uv.exe").touch()  # on the owner's PATH since Clark started
    assert page._uv() == str(tmp_path / "uv.exe")


@pytest.mark.parametrize(
    ("row", "service"),
    [
        ({"url": "https://api.githubcopilot.com/mcp"}, "github"),
        ({"url": "https://mcp.notion.com.evil.example/mcp"}, None),
        ({"command": r"C:\bin\uv.exe", "args": ["--directory", "D:\\x", "run", "--quiet", "dooray-mcp"]}, "dooray"),
        ({"command": "uv", "args": ["--directory", "D:\\x", "run", "kakaotalk-mcp", "mcp"]}, "kakaotalk"),
        ({"command": r"D:\x\.venv\Scripts\kakaotalk-mcp.exe", "args": ["mcp"]}, "kakaotalk"),
        ({"command": r"D:\x\.venv\Scripts\kakaotalk-mcp.exe", "args": ["status"]}, None),
        ({"command": "npx", "args": ["run", "dooray-mcp"]}, None),
        ({"command": "uv", "args": ["run", "dooray-mcp", "login"]}, None),
    ],
)
def test_a_server_added_by_hand_is_known_as_the_service(row, service):
    transport = "http" if "url" in row else "stdio"
    assert page.service_of({"transport": transport, "url": None, "command": None, "args": [], **row}) == service


async def test_one_sign_in_window_opens_with_a_fixed_command(tmp_path, uv, monkeypatch):
    monkeypatch.setattr(page, "ANSWER_SECONDS", 0.01)
    monkeypatch.setenv("CLARK_TEST_SECRET", "s3cret")
    folder = project(tmp_path / "p", "dooray-mcp")
    db, started, end = Servers(), [], asyncio.Event()
    for name, runs in (("a", ["dooray-mcp"]), ("b", ["dooray-mcp"]), ("k", ["kakaotalk-mcp", "mcp"])):
        row = {"name": name, "transport": "stdio", "command": uv, "args": ["--directory", folder, "run", *runs]}
        await db.insert("mcp_servers", row)

    class Window:
        returncode = 1

        async def communicate(self):
            await end.wait()
            return None, b"noise\nSign-in did not finish"

    async def start(*argv, **kw):
        started.append((argv, kw["env"]))
        return Window()

    monkeypatch.setattr(page.asyncio, "create_subprocess_exec", start)
    assert (await call(db, "mcp.login", name="k")).code == "refused"
    assert (await call(db, "mcp.login", name="a")).data == (await call(db, "mcp.login", name="a")).data
    assert "Another sign-in window" in (await call(db, "mcp.login", name="b")).message
    ((argv, env),) = started
    assert argv == (uv, "--directory", folder, "run", "--quiet", "dooray-mcp", "login")
    assert "CLARK_TEST_SECRET" not in env
    waits = asyncio.create_task(call(db, "mcp.login", name="a"))
    await asyncio.sleep(0)
    end.set()
    out = await waits
    assert out.code == "failed" and out.message.endswith("Sign-in did not finish") and page._logins == {}
