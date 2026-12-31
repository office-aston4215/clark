"""The Devices page's ops and view: devices, home and places against the real tables (marker db), credentials with a
fake table and keyring, values sealed as the app seals them."""

import uuid
from datetime import UTC, datetime

import httpx
import pytest
from keyring.errors import KeyringError

from clark.common import credentials
from clark.protocol import ui
from clark.ui_api import devices as page
from clark.ui_api import ops, views

CALLER = ops.Caller(str(uuid.uuid4()), "windows")


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


@pytest.fixture
async def places(db):
    """`notify.home` and `notify.places` as the test found them, put back after."""
    before = (await db.setting("notify.home"), await db.setting("notify.places") or [])
    assert not any(p["name"].startswith("t-place") for p in before[1]), "a test place is live in notify.places"
    yield before
    await db.rpc("setting_set", p_key="notify.home", p_value=before[0])
    await db.rpc("setting_set", p_key="notify.places", p_value=before[1])


@pytest.mark.db
async def test_home_and_places(db, places):
    assert (await call(db, "device.home", lat=-33.8, lon=151.2, radius=80)).data == {
        "warning": "Android geofences are unreliable below 100 m."
    }
    assert await db.setting("notify.home") == {"lat": -33.8, "lon": 151.2, "radius_m": 80}
    for bad in ({"lat": 91, "lon": 0}, {"lat": 0, "lon": 181}, {"lat": 0, "lon": 0, "radius": 0}):
        assert (await call(db, "device.home", **bad)).code == "invalid"
    assert (await call(db, "device.home.clear")).ok and await db.setting("notify.home") is None
    assert (await call(db, "device.place.add", name="t-place a", lat=1, lon=2, radius=200)).data == {"warning": None}
    assert (await call(db, "device.place.add", name="t-place b", lat=3, lon=4, radius=200)).ok
    assert (await call(db, "device.place.add", name="t-place a", lat=5, lon=6, radius=300)).ok  # replaced in place
    names = [(p["name"], p["lat"]) for p in await db.setting("notify.places")][-2:]
    assert names == [("t-place a", 5), ("t-place b", 3)]
    assert (await call(db, "device.place.add", name=" t-place c", lat=1, lon=2, radius=200)).code == "invalid"
    view = await views.VIEWS["devices"].read(db, {})
    assert {"t-place a", "t-place b"} <= {p["name"] for p in view["places"]}
    assert (await call(db, "device.place.rm", name="t-place a")).data == {"orphaned_triggers": []}
    assert (await call(db, "device.place.rm", name="t-place a")).code == "not_found"


@pytest.mark.db
async def test_health_clear_deletes_every_sample(db):
    for i in range(2):
        await db.insert(
            "health_samples",
            {
                "kind": "steps",
                "start_at": f"2026-12-2{i}T00:00:00Z",
                "end_at": f"2026-12-2{i}T08:00:00Z",
                "value": 1,
                "source": "watch",
                "external_id": f"t-op-{i}",
            },
        )
    assert (await call(db, "health.clear")).data["count"] >= 2
    assert await db.select("health_samples") == [] and (await call(db, "health.clear")).data == {"count": 0}
    assert (await db.select("system_state", id=1))[0]["health_cleared_at"]
    rows = await db.select("audit_log", action="health.clear", order="at")
    assert rows[-1]["target"] is None and rows[-1]["details"] == {"device": CALLER.device_id}  # no count


@pytest.mark.db
async def test_a_place_keeps_its_speak_and_is_not_home(db, places):
    fence = {"name": "T office", "lat": 1, "lon": 2, "radius": 150}

    async def speak():
        return next(p for p in await db.setting("notify.places") if p["name"] == "T office")["speak"]

    assert (await call(db, "device.place.add", **fence)).ok and await speak() is False
    assert (await call(db, "device.place.add", **fence, speak=True)).ok and await speak() is True
    assert (await call(db, "device.place.add", **fence | {"radius": 200})).ok and await speak() is True
    out = await call(db, "device.place.add", **fence | {"name": "home"})
    assert out.code == "invalid" and "Home" in out.message


async def test_the_geofence_limit(monkeypatch):
    class Settings:
        async def setting(self, key):
            return [{"name": f"p{i}"} for i in range(100)] if key == "notify.places" else None

        def invalidate_settings(self):
            pass  # nothing is cached here

    out = await call(Settings(), "device.place.add", name="one more", lat=1, lon=2, radius=200)
    assert out.code == "refused" and "100 geofences" in out.message
    assert (await call(Settings(), "device.home", lat=1, lon=2)).code == "refused"


@pytest.mark.db
async def test_device_view_and_rm(db):
    row = await db.insert(
        "devices",
        {"id": str(uuid.uuid4()), "name": f"t-{uuid.uuid4().hex[:8]}", "platform": "android", "fcm_token": "tok"},
    )
    try:
        (d,) = [d for d in (await views.VIEWS["devices"].read(db, {}))["devices"] if d["id"] == row["id"]]
        assert (d["connected"], d["fcm"], d["owner_until"], d["control"], d["battery"]) == (
            False,
            True,
            None,
            False,
            None,
        )
        assert d["paired_at"] == row["created_at"] and d["seen_at"] is None
        assert (await call(db, "device.rm", id=row["id"])).ok
        assert await db.select("devices", id=row["id"]) == [] and await db.select("removed_devices", id=row["id"])
        assert (await call(db, "device.rm", id=row["id"])).code == "not_found"
        assert (await call(db, "device.sessions", device=row["id"])).data == {"sessions": [], "total": 0, "week": 0}
        assert (await call(db, "device.recipe.rm", platform="android", name="none")).code == "not_found"
    finally:
        await db.delete("devices", id=row["id"])
        await db.delete("removed_devices", id=row["id"])


def test_the_view_says_whether_a_watch_is_worn():
    row = dict.fromkeys(
        (
            "screen_on",
            "locked",
            "earphones",
            "at_home",
            "place",
            "owner_until",
            "fcm_token",
            "control",
            "battery",
            "network",
            "foreground_app",
            "last_input_at",
            "created_at",
            "connected_at",
            "disconnected_at",
            "state_at",
        )
    )
    row |= {"id": "w", "name": "Watch", "platform": "wear", "capabilities": [], "worn": True}
    assert page._device(row, datetime.now(UTC), None, None, [], None)["worn"] is True


@pytest.mark.db
async def test_a_running_session_is_in_the_view_and_can_be_stopped(db):
    slug = f"t-ui-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": slug, "platform": "windows"})

    async def shown():
        return next(d for d in (await views.VIEWS["devices"].read(db, {}))["devices"] if d["id"] == device["id"])

    try:
        assert "device_sessions" in views.VIEWS["devices"].tables
        assert (await shown())["session"] is None and (await shown())["screen"] is None  # never reported: not "off"
        row = await db.insert(
            "device_sessions", {"device_id": device["id"], "agent_id": agent["id"], "goal": "open notepad"}
        )
        assert (await shown())["session"] == {
            "id": row["id"],
            "agent": slug,
            "goal": "open notepad",
            "started_at": row["started_at"],
        }
        assert (await call(db, "device.session.stop", id=row["id"])).data == {}
        assert (await db.select("device_sessions", id=row["id"]))[0]["stop_at"]
        await db.update("device_sessions", {"ended_at": "now", "outcome": "stopped"}, id=row["id"])
        assert (await call(db, "device.session.stop", id=row["id"])).code == "not_found"
        page_ = (await call(db, "device.sessions", device=device["id"], limit=1)).data
        assert (page_["total"], page_["week"], (await shown())["session"]) == (1, 1, None)
    finally:
        await db.delete("agents", id=agent["id"])
        await db.delete("devices", id=device["id"])


def test_steps_in_words():
    steps = [
        {
            "actions": [{"op": "open_app", "app": "Catchtable"}, {"op": "look"}],
            "on": [None, None],
            "done": 2,
            "stop": None,
        },
        {
            "actions": [{"op": "set_text", "target": 3, "text": "Mingles"}, {"op": "click", "target": 4}],
            "on": ["Search", "Go"],
            "done": 1,
            "stop": "not_found",
        },
        {
            "actions": [
                {"op": "set_text", "target": 1, "credential": "bank", "part": "user"},
                {"op": "set_text", "target": 2, "credential": "bank", "part": "password"},
            ],
            "on": ["ID", "Password"],
            "done": 2,
            "stop": None,
        },
        {"actions": [{"op": "click", "target": 9}], "refused": True},
        {"actions": [{"op": "click", "target": 9}], "done": 1, "stop": None},  # stored before the names were
        {
            "replay": 1,
            "action": {"op": "click", "locator": {"role": "Button", "name": "Reserve", "path": []}},
            "stop": None,
        },
        {"actions": [{"op": "open_link", "url": "https://a.com/x?token=s"}], "on": [None], "done": 1, "stop": None},
        {
            "actions": [{"op": "keypad", "credential": "smart-login", "part": "password"}],
            "on": [None],
            "done": 1,
            "stop": None,
        },
        {"answer": "done"},
    ]
    assert page.words(steps) == [
        "Open Catchtable",
        "Type “Mingles” in Search",
        "Type the saved login bank",
        "Click",
        "Click Reserve",
        "Open a.com",
        "Enter the saved login smart-login on the keypad",
    ]


@pytest.mark.db
async def test_who_may_use_a_device_and_what_it_did_last(db):
    slug = f"t-ui-{uuid.uuid4().hex[:8]}"
    device = await db.insert(
        "devices", {"id": str(uuid.uuid4()), "name": slug, "platform": "windows", "foreground_app": "excel"}
    )
    agent = await db.insert(
        "agents", {"slug": slug, "name": "T Research", "enabled": True, "permissions": {"devices": [device["id"]]}}
    )

    async def shown():
        return next(d for d in (await views.VIEWS["devices"].read(db, {}))["devices"] if d["id"] == device["id"])

    try:
        d = await shown()
        assert (d["agents"], d["front"], d["last"]) == (["T Research"], "excel", None)
        row = await db.insert(
            "device_sessions",
            {
                "device_id": device["id"],
                "agent_id": agent["id"],
                "goal": "g",
                "ended_at": "now",
                "outcome": "done",
                "result": "ok",
                "steps": [{"actions": [{"op": "back"}], "done": 1}],
            },
        )
        assert (await shown())["last"] | {"ended_at": None} == {"goal": "g", "outcome": "done", "ended_at": None}
        assert (await call(db, "device.session", id=row["id"])).data == {
            "result": "ok",
            "recipe": None,
            "steps": ["Go back"],
        }
        await db.update("agents", {"enabled": False}, id=agent["id"])
        assert (await shown())["agents"] == []
    finally:
        await db.delete("agents", id=agent["id"])
        await db.delete("devices", id=device["id"])


class FakeDb:
    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.rpcs: list = []

    async def select(self, table, *, order=None, **eq):
        return [r for r in self.rows.values() if all(r[k] == v for k, v in eq.items())]

    async def insert(self, table, row):
        self.rows[row["name"]] = row
        return row

    async def update(self, table, values, **eq):
        self.rows[eq["name"]].update(values)

    async def delete(self, table, **eq):
        self.rows.pop(eq["name"])

    async def rpc(self, name, **args):
        self.rpcs.append((name, args))


@pytest.fixture
def env(monkeypatch):
    db, kept = FakeDb(), {}
    monkeypatch.setattr(credentials.keyring, "set_password", lambda svc, name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(credentials.keyring, "get_password", lambda svc, name: kept.get(name))
    monkeypatch.setattr(credentials.keyring, "delete_password", lambda svc, name: kept.pop(name))
    monkeypatch.setattr(page, "opened", lambda v: v.sealed.removeprefix("sealed:"))  # the seal is test_models'
    return db, kept


def s(text: str) -> dict:
    return {"sealed": f"sealed:{text}"}


async def test_credentials(env, monkeypatch):
    db, kept = env
    out = await call(db, "cred.add", name="bank", sites=["bank.example.com"], user=s("me"), password=s("pw"))
    assert out.ok, out.message
    assert db.rows["bank"]["parts"] == ["user", "password"] and db.rows["bank"]["sites"] == ["bank.example.com"]
    assert credentials.load("bank").password == "pw" and "pw" not in repr(db.rpcs)
    assert [a["p_action"] for n, a in db.rpcs if n == "audit_write"] == ["cred.add"]
    assert (await call(db, "cred.edit", name="bank", apps=["BankApp"])).ok
    assert db.rows["bank"]["apps"] == ["BankApp"] and credentials.load("bank").user == "me"
    for bad in (
        {"name": "bank", "user": s("x")},
        {"name": "Bad Name", "user": s("x")},
        {"name": "new"},
        {"name": "new", "apps": ["Chrome.exe"], "user": s("x")},
        {"name": "new", "sites": ["a.com,b.com"], "user": s("x")},
        {"name": "new", "totp": s("not a seed!")},
    ):
        assert not (await call(db, "cred.add", **bad)).ok, bad
    assert (await call(db, "cred.edit", name="none", user=s("x"))).code == "not_found"

    def boom(*a):
        raise KeyringError("locked")

    monkeypatch.setattr(credentials.keyring, "set_password", boom)
    assert (await call(db, "cred.add", name="other", user=s("x"))).code == "failed" and "other" not in db.rows
    assert (await call(db, "cred.rm", name="bank")).ok and "bank" not in db.rows and not kept
    assert (await call(db, "cred.rm", name="bank")).code == "not_found"


async def test_a_sign_in_on_the_browser_page(env, monkeypatch):
    db, kept = env
    mail, edits = {"slug": "mail", "permissions": {"browser": True, "credentials": ["old"]}}, []

    async def row(_, slug):
        if slug != "mail":
            raise page.agents.AgentsError("no such Agent")
        return mail

    async def edit(_, slug, values):
        edits.append((slug, values))

    monkeypatch.setattr(page.agents, "row", row)
    monkeypatch.setattr(page.agents, "edit", edit)
    mine = {"site": "mail.example.com", "user": s("Me@example.com"), "password": s("pw1")}
    assert (await call(db, "cred.signin", **mine)).data == {"state": "new", "name": "mail-example"} and not kept
    assert not (await call(db, "cred.signin_save", **mine, agent="nobody")).ok and not kept
    assert (await call(db, "cred.signin_save", **mine, agent="mail")).data["name"] == "mail-example"
    assert db.rows["mail-example"]["sites"] == ["mail.example.com"]
    assert edits == [("mail", {"permissions": {"browser": True, "credentials": ["old", "mail-example"]}})]

    assert (await call(db, "cred.signin", **mine | {"user": s("me@example.com")})).data["state"] == "same"
    changed = mine | {"password": s("pw2")}
    assert (await call(db, "cred.signin", **changed)).data == {"state": "changed", "name": "mail-example"}
    assert (await call(db, "cred.signin_save", **changed)).ok and len(edits) == 1  # who may use it stays
    assert (
        credentials.load("mail-example").password == "pw2" and credentials.load("mail-example").user == "Me@example.com"
    )
    another = mine | {"user": s("you@example.com")}
    assert (await call(db, "cred.signin_save", **another)).data == {"state": "new", "name": "mail-example-2"} and len(
        edits
    ) == 1
    # no user seen, and two accounts: neither is taken for the changed one
    assert (await call(db, "cred.signin", site="mail.example.com", password=s("pw9"))).data["state"] == "new"
    # a credential of the site above it counts; another site's never does
    assert (await call(db, "cred.signin", site="in.mail.example.com", password=s("pw2"))).data["state"] == "same"
    assert (await call(db, "cred.signin", site="example.com", password=s("pw2"))).data == {
        "state": "new",
        "name": "example",
    }
    for bad in ("127.0.0.1", "localhost", "a.com,b.com", ""):
        assert not (await call(db, "cred.signin", site=bad, password=s("x"))).ok, bad
    assert "pw" not in repr(db.rpcs)


def test_a_sites_name():
    names = {
        "www.example.com": "example",
        "portal.kaist.ac.kr": "portal-kaist",
        "naver.com": "naver",
        "a.co": "a",
        "-x.com": "x",
    }
    assert {k: page._site_name(k) for k in names} == names


@pytest.fixture
def map_search(monkeypatch):
    """The address search answered by `answer(request)`, without the network and without the wait between requests."""
    asked: list[httpx.Request] = []

    def serve(answer):
        def handler(request):
            asked.append(request)
            return answer(request)

        def client():
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"User-Agent": "Clark"})

        monkeypatch.setattr(page, "SEARCH_CLIENT", client)
        return asked

    monkeypatch.setattr(page, "SEARCH_EVERY", 0.0)
    monkeypatch.setattr(page, "_searched", {})
    return serve


async def test_an_address_is_searched_once_and_only_sound_places_come_back(map_search):
    good = {"display_name": "24, Hwangsaeul-ro", "lat": "37.38", "lon": "127.12", "extra": 1}
    asked = map_search(
        lambda r: httpx.Response(
            200, json=[good, {"display_name": "x", "lat": "nan", "lon": "1"}, {"lat": "1"}, "text", good | {"lat": 91}]
        )
    )
    for text in ("Hwangsaeul-ro 24", "  Hwangsaeul-ro   24 "):
        out = await call(None, "device.place.search", text=text)
        assert out.data == {"places": [{"name": "24, Hwangsaeul-ro", "lat": 37.38, "lon": 127.12}]}
    (request,) = asked  # the second answer was kept
    assert dict(request.url.params) == {"q": "Hwangsaeul-ro 24", "format": "jsonv2", "limit": "5"}
    assert request.headers["user-agent"] == "Clark"
    for bad in ("", "   ", "a" * 201):
        assert (await call(None, "device.place.search", text=bad)).code == "invalid"


async def test_an_address_search_that_fails_says_so(map_search):
    def down(request):
        raise httpx.ConnectError("refused")

    for answer in (
        down,
        lambda r: httpx.Response(503),
        lambda r: httpx.Response(200, text="<html>"),
        lambda r: httpx.Response(200, json={"error": "x"}),
        lambda r: httpx.Response(200, content=b"[" + b" " * page.SEARCH_BYTES + b"]"),
    ):
        map_search(answer)
        out = await call(None, "device.place.search", text="Seoul")
        assert out.code == "failed" and "OpenStreetMap" in out.message
    assert page._searched == {}


def test_the_search_names_only_the_product():
    assert page.SEARCH_CLIENT().headers["User-Agent"] == "Clark"


async def test_searches_are_a_second_apart(map_search, monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    map_search(lambda r: httpx.Response(200, json=[]))
    monkeypatch.setattr(page, "SEARCH_EVERY", 1.0)
    monkeypatch.setattr(page, "_search_at", -page.math.inf)
    monkeypatch.setattr(page.asyncio, "sleep", sleep)
    for text in ("a", "b"):
        assert (await call(None, "device.place.search", text=text)).data == {"places": []}
    assert waits[0] == 0 and 0.5 < waits[1] <= 1


async def test_a_recipes_steps_in_words():
    steps = [
        {"op": "open_app", "app": "Catchtable"},
        {"op": "set_text", "locator": {"role": "Edit", "name": "Search", "path": []}, "text": "{place}"},
        {"op": "wait", "ms": 500},
    ]

    class Recipes:
        async def one(self, table, *, columns, **eq):
            return {"steps": steps} if eq == {"platform": "android", "name": "book"} else None

    out = await call(Recipes(), "device.recipe", platform="android", name="book")
    assert out.data == {"steps": ["Open Catchtable", "Type “{place}” in Search"]}
    assert (await call(Recipes(), "device.recipe", platform="windows", name="book")).code == "not_found"


def test_the_known_apps_have_the_names_a_credential_needs():
    devices = [{"foreground_app": a} for a in ("excel.exe", "chrome.exe", None, "Bad Name")]
    recipes = [{"final": {"app": "com.coupang.mobile"}}, {"final": None}]
    assert page._apps(devices, recipes, [{"apps": ["GlobalProtect"]}]) == [
        "GlobalProtect",
        "com.coupang.mobile",
        "excel.exe",
    ]


@pytest.mark.db
async def test_a_recipe_counts_the_sessions_that_followed_it(db):
    slug = f"t-ui-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": slug, "platform": "windows"})
    try:
        ended = {"device_id": device["id"], "agent_id": agent["id"], "goal": "g", "ended_at": "now", "recipe": slug}
        await db.insert("device_sessions", ended)  # the one it was saved from
        await db.insert("device_recipes", {"platform": "windows", "app": "Excel", "name": slug, "steps": []})
        await db.insert("device_sessions", ended)
        view = await views.VIEWS["devices"].read(db, {})
        assert next(r for r in view["recipes"] if r["name"] == slug)["used"] == 1
    finally:
        await db.delete("device_recipes", name=slug)
        await db.delete("agents", id=agent["id"])
        await db.delete("devices", id=device["id"])
