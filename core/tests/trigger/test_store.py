import json
import re
import uuid

import httpx
import pytest

from clark.common import logs
from clark.kernel import google
from clark.protocol import contracts
from clark.trigger import store

pytestmark = pytest.mark.db
HEX64 = re.compile(r"[0-9a-f]{64}")
EMAIL = f"t-{uuid.uuid4().hex[:8]}@example.com"


@pytest.fixture
def keys(monkeypatch):
    kept: dict[str, str] = {}
    monkeypatch.setattr(store.keyring, "set_password", lambda svc, name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(store.keyring, "get_password", lambda svc, name: kept.get(name))

    def delete(svc, name):
        if name not in kept:
            raise store.PasswordDeleteError("absent")
        del kept[name]

    monkeypatch.setattr(store.keyring, "delete_password", delete)
    return kept


@pytest.fixture
async def agents(db):
    """Two disabled Agents; `rcv` may use EMAIL, `plain` may not. EMAIL is a connected account."""
    before = await db.setting("google.accounts")
    await db.update("settings", {"value": [*before, EMAIL]}, key="google.accounts")
    tag = uuid.uuid4().hex[:8]
    rows = {
        "rcv": await db.insert(
            "agents",
            {"slug": f"t-rcv-{tag}", "name": "r", "enabled": False, "permissions": {"google_accounts": [EMAIL]}},
        ),
        "plain": await db.insert("agents", {"slug": f"t-plain-{tag}", "name": "p", "enabled": False}),
        "str": await db.insert(
            "agents", {"slug": f"t-str-{tag}", "name": "s", "enabled": False, "permissions": {"google_accounts": EMAIL}}
        ),  # a string, not a list
    }
    yield rows
    for row in rows.values():
        await db.delete("agents", id=row["id"])  # cascades to triggers
    now = await db.setting("google.accounts")  # read again: an account connected meanwhile stays (D-AW)
    await db.update("settings", {"value": [a for a in now if a != EMAIL]}, key="google.accounts")


@pytest.mark.parametrize(
    ("kind", "spec", "agent", "message"),
    [
        ("nope", {}, "rcv", "Unknown trigger kind"),
        ("gmail", ["x"], "rcv", "JSON object"),
        ("gmail", {"account": EMAIL, "bogus": 1}, "rcv", "Unknown spec field"),
        ("gmail", {"account": "nobody@example.com"}, "rcv", "not a connected"),
        ("gmail", {"account": EMAIL}, "plain", "no permission"),
        ("gmail", {"account": EMAIL}, "str", "no permission"),
        ("gmail", {}, "rcv", "spec.account"),
        ("calendar", {"account": EMAIL, "calendar": ".."}, "rcv", "spec.calendar"),
        ("schedule", {}, "rcv", "exactly one"),
        ("schedule", {"cron": "* * * * *", "at": "2030-01-01T00:00"}, "rcv", "exactly one"),
        ("schedule", {"cron": "61 * * * *"}, "rcv", "Invalid cron"),
        ("schedule", {"cron": "* * * * *", "timezone": "Mars/Base"}, "rcv", "Unknown time zone"),
        ("schedule", {"at": "tomorrow"}, "rcv", "ISO datetime"),
        ("webhook", {"auth": "none"}, "rcv", "hmac"),
        ("device", {"field": "screen_on", "bogus": 1}, "rcv", "Unknown spec field"),
        ("device", {}, "rcv", "spec.field"),
        ("device", {"field": "volume"}, "rcv", "spec.field"),
        ("device", {"field": "locked", "value": "true"}, "rcv", "spec.value"),
        ("device", {"field": "locked", "device": "phone"}, "rcv", "spec.device"),
    ],
)
async def test_create_refuses(db, agents, keys, kind, spec, agent, message):
    with pytest.raises(store.TriggerError, match=message):
        await store.create(db, agent_slug=agents[agent]["slug"], kind=kind, spec=spec, created_by=None)
    assert await store.listing(db, agents[agent]["slug"]) == []


async def test_device_spec(db, agents, keys):
    slug = agents["plain"]["slug"]
    device = str(uuid.uuid4())
    row, secret = await store.create(db, agent_slug=slug, kind="device", spec={"field": "at_home"}, created_by=None)
    assert (row["spec"], row["cursor"], secret) == ({"field": "at_home"}, {}, None)
    row, _ = await store.create(
        db, agent_slug=slug, kind="device", spec={"field": "locked", "device": device, "value": False}, created_by=None
    )
    assert row["spec"] == {"field": "locked", "device": device, "value": False}


@pytest.fixture
async def well(db):
    agent = await db.insert(
        "agents",
        {"slug": f"t-well-{uuid.uuid4().hex[:8]}", "name": "w", "enabled": False, "permissions": {"health": True}},
    )
    yield agent["slug"]
    await db.delete("agents", id=agent["id"])


async def test_health_spec(db, agents, well):
    for spec in (
        {"kind": "heart_rate", "above": 120, "for_minutes": 10},
        {"kind": "blood_oxygen", "below": 90.5},
        {"kind": "steps", "above": 10000},
        {"kind": "sleep", "value": "awake"},
    ):
        row, _ = await store.create(db, agent_slug=well, kind="health", spec=spec, created_by=None)
        assert row["spec"] == spec
    with pytest.raises(store.TriggerError, match="may not read health data"):
        await store.create(
            db,
            agent_slug=agents["rcv"]["slug"],
            kind="health",
            spec={"kind": "heart_rate", "above": 120},
            created_by=None,
        )


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"kind": "heart_rate"}, "exactly one"),
        ({"kind": "heart_rate", "above": 120, "below": 50}, "exactly one"),
        ({"kind": "steps", "below": 100}, "only above"),
        ({"kind": "heart_rate", "value": "asleep"}, "exactly one"),
        ({"kind": "heart_rate", "above": 120, "value": "asleep"}, "exactly one"),
        ({"kind": "heart_rate", "above": 120, "for_minutes": 0}, "for_minutes must be a positive"),
        ({"kind": "heart_rate", "above": 120, "for_minutes": 1441}, "at most 1440"),
        ({"kind": "blood_oxygen", "below": 90, "for_minutes": 5}, "only for heart_rate"),
        ({"kind": "heart_rate", "above": True}, "above must be a positive"),
        ({"kind": "heart_rate", "above": "120"}, "above must be a positive"),
        ({"kind": "sleep", "value": "tired"}, "asleep or awake"),
        ({"kind": "sleep", "value": "asleep", "above": 1}, "asleep or awake"),
        ({"kind": "stress", "above": 5}, "spec.kind must be"),
        ({"above": 5}, "spec.kind must be"),
        ({"kind": "steps", "above": 5, "app": "*"}, "Unknown spec field"),
    ],
)
async def test_health_spec_refused(db, well, spec, message):
    with pytest.raises(store.TriggerError, match=message):
        await store.create(db, agent_slug=well, kind="health", spec=spec, created_by=None)


async def test_create_unknown_agent(db, keys):
    with pytest.raises(store.TriggerError, match="does not exist"):
        await store.create(db, agent_slug="no-such-agent", kind="webhook", spec={}, created_by=None)


async def test_defaults(db, agents, keys):
    rcv = agents["rcv"]["slug"]
    gmail, _ = await store.create(db, agent_slug=rcv, kind="gmail", spec={"account": EMAIL}, created_by=None)
    cal, _ = await store.create(db, agent_slug=rcv, kind="calendar", spec={"account": EMAIL}, created_by=None)
    cron, _ = await store.create(db, agent_slug=rcv, kind="schedule", spec={"cron": "0 9 * * *"}, created_by=None)
    at, _ = await store.create(db, agent_slug=rcv, kind="schedule", spec={"at": "2030-01-01T09:00"}, created_by=None)
    assert gmail["spec"] == {"account": EMAIL, "label": "INBOX"}
    assert cal["spec"] == {"account": EMAIL, "calendar": "primary"}
    zone = await db.setting("schedules.default_timezone")
    assert cron["spec"] == {"cron": "0 9 * * *", "timezone": zone}
    assert at["spec"]["at"].startswith("2030-01-01T09:00:00+") and at["spec"]["timezone"] == zone


async def test_create_webhook_secret_in_keyring_only(db, agents, keys):
    row, secret = await store.create(db, agent_slug=agents["rcv"]["slug"], kind="webhook", spec={}, created_by=None)
    assert HEX64.fullmatch(secret) and keys[f"webhook:{row['id']}"] == secret
    assert secret not in str(row) and secret not in str(await store.listing(db, agents["rcv"]["slug"]))
    assert secret not in store.describe(row, {agents["rcv"]["id"]: "x"})
    await store.remove(db, row["id"])
    assert keys == {} and await store.listing(db, agents["rcv"]["slug"]) == []


async def test_agent_can_create_trigger_for_another_agent(db, agents, keys):
    await db.insert("agent_routes", {"from_agent": agents["rcv"]["id"], "to_agent": agents["plain"]["id"]})
    row, _ = await store.create(
        db,
        agent_slug=agents["plain"]["slug"],
        kind="schedule",
        spec={"cron": "* * * * *"},
        created_by=agents["rcv"]["id"],
    )
    assert row["agent_id"] == agents["plain"]["id"] and row["created_by"] == agents["rcv"]["id"]


async def test_calendar_trigger_needs_account_permission_of_receiver(db, agents, keys):
    # the creator may use the account; the receiving Agent may not
    await db.insert("agent_routes", {"from_agent": agents["rcv"]["id"], "to_agent": agents["plain"]["id"]})
    with pytest.raises(store.TriggerError, match="no permission"):
        await store.create(
            db,
            agent_slug=agents["plain"]["slug"],
            kind="calendar",
            spec={"account": EMAIL},
            created_by=agents["rcv"]["id"],
        )


async def test_remove_unknown(db, keys):
    with pytest.raises(store.TriggerError, match="not a trigger id"):
        await store.remove(db, "x")
    with pytest.raises(store.TriggerError, match="No trigger"):
        await store.remove(db, str(uuid.uuid4()))


async def test_remove_agent_removes_what_its_triggers_hold(db, agents, keys, monkeypatch, tmp_path):
    """D-AS: the webhook secret leaves keyring, the Calendar channel and the account's Gmail watch are stopped, the
    logs are deleted; then the row is gone."""
    keys.update(
        {
            "google.oauth_client": json.dumps({"client_id": "c", "client_secret": "s"}),
            f"google:{EMAIL}": json.dumps({"refresh_token": "rt"}),
        }
    )
    calls = []

    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        calls.append((req.url.path, json.loads(req.content) if req.content else None))
        return httpx.Response(204) if "channels" in req.url.path else httpx.Response(200, json={})

    agent = agents["rcv"]
    hook, _ = await store.create(db, agent_slug=agent["slug"], kind="webhook", spec={}, created_by=None)
    await db.insert(
        "triggers",
        {"agent_id": agent["id"], "kind": "gmail", "enabled": False, "spec": {"account": EMAIL, "label": "INBOX"}},
    )
    await db.insert(
        "triggers",
        {
            "agent_id": agent["id"],
            "kind": "calendar",
            "enabled": False,
            "spec": {"account": EMAIL, "calendar": "primary"},
            "cursor": {"channel_id": "ch-1", "resource_id": "r-1"},
        },
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    log = logs.log_path(f"agent:{agent['slug']}")
    log.parent.mkdir(exist_ok=True)
    log.write_text("x")
    home = tmp_path / "agents" / agent["slug"]  # its default workspace (no `workspace` set)
    home.mkdir(parents=True)
    await db.upsert("heartbeats", {"kind": "process", "id": f"agent:{agent['slug']}", "at": "now"})
    assert store.secret_name(hook["id"]) in keys

    await store.remove_agent(db, agent, lambda email: google.GoogleApi(email, httpx.MockTransport(handle)))
    assert store.secret_name(hook["id"]) not in keys
    assert sorted(calls) == [
        ("/calendar/v3/channels/stop", {"id": "ch-1", "resourceId": "r-1"}),
        ("/gmail/v1/users/me/stop", None),
    ]
    assert await db.select("agents", id=agent["id"]) == [] and await db.select("triggers", agent_id=agent["id"]) == []
    assert not log.exists() and not home.exists()
    assert await db.select("heartbeats", kind="process", id=f"agent:{agent['slug']}") == []


async def test_remove_agent_takes_a_trigger_created_meanwhile(db, agents, keys, monkeypatch):
    """A webhook added while the removal runs (Core may add one) still loses its secret through `remove`."""
    agent = agents["plain"]
    await store.create(db, agent_slug=agent["slug"], kind="webhook", spec={}, created_by=None)
    real, made = store.remove, []

    async def remove(db_, trigger_id, api_for):
        if not made:
            made.append(await store.create(db, agent_slug=agent["slug"], kind="webhook", spec={}, created_by=None))
        await real(db_, trigger_id, api_for)

    monkeypatch.setattr(store, "remove", remove)
    await store.remove_agent(db, agent)
    assert made and keys == {}


async def test_last_input_at_not_a_field(db):
    with pytest.raises(store.TriggerError, match="spec.field"):
        await store._device_spec(db, {"field": "last_input_at"})


async def test_liveness_fields_accepted(db):
    assert await store._device_spec(db, {"field": "foreground_app"}) == {"field": "foreground_app"}
    assert await store._device_spec(db, {"field": "foreground_app", "value": "chrome.exe"}) == {
        "field": "foreground_app",
        "value": "chrome.exe",
    }
    for name in ("wifi", "bluetooth"):
        assert await store._device_spec(db, {"field": "network", "value": name}) == {"field": "network", "value": name}
    assert await store._device_spec(db, {"field": "in_use"}) == {"field": "in_use"}
    assert await store._device_spec(db, {"field": "in_use", "value": False}) == {"field": "in_use", "value": False}
    assert await store._device_spec(db, {"field": "battery", "below": 20}) == {"field": "battery", "below": 20}
    assert await store._device_spec(db, {"field": "battery", "above": 99}) == {"field": "battery", "above": 99}


@pytest.mark.parametrize(
    "spec",
    [
        {"field": "battery"},
        {"field": "battery", "below": 20, "above": 30},
        {"field": "battery", "below": 0},
        {"field": "battery", "above": 100},
        {"field": "battery", "below": True},
        {"field": "battery", "below": 20.5},
        {"field": "battery", "below": 20, "value": 20},
        {"field": "locked", "below": 20},
    ],
)
async def test_battery_needs_one_threshold(db, spec):
    with pytest.raises(store.TriggerError, match="below|above"):
        await store._device_spec(db, spec)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"field": "network"}, "spec.value for network must be one of wifi, cellular, ethernet, bluetooth, none"),
        (
            {"field": "network", "value": "5g"},
            "spec.value for network must be one of wifi, cellular, ethernet, bluetooth, none",
        ),
        ({"field": "foreground_app", "value": ""}, "spec.value for foreground_app"),
        ({"field": "foreground_app", "value": "a" * 201}, "spec.value for foreground_app"),
        ({"field": "foreground_app", "value": "a\nb"}, "spec.value for foreground_app"),
        ({"field": "foreground_app", "value": True}, "spec.value for foreground_app"),
        ({"field": "in_use", "value": "yes"}, "spec.value for in_use must be true or false"),
    ],
)
async def test_network_value_checked(db, spec, message):
    with pytest.raises(store.TriggerError, match=message):
        await store._device_spec(db, spec)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"field": "unlock", "value": True}, "spec.value for unlock must be one of none, ready, paused"),
        ({"field": "unlock", "value": "open"}, "spec.value for unlock must be one of none, ready, paused"),
        ({"field": "control", "value": "ready"}, "spec.value for control must be true or false"),
        ({"field": "locked", "value": "true"}, "spec.value for locked must be true or false"),
    ],
)
async def test_device_spec_refuses_a_wrong_value(db, spec, message):
    with pytest.raises(store.TriggerError, match=message):
        await store._device_spec(db, spec)


async def test_device_spec_types_the_value_by_field(db):
    assert await store._device_spec(db, {"field": "unlock", "value": "ready"}) == {"field": "unlock", "value": "ready"}
    assert await store._device_spec(db, {"field": "control", "value": True}) == {"field": "control", "value": True}
    assert await store._device_spec(db, {"field": "unlock"}) == {"field": "unlock"}


@pytest.mark.parametrize("bad", [[], [0], ["x"], 10, [-5], [True]])
async def test_before_minutes_refused(db, agents, keys, bad):
    with pytest.raises(store.TriggerError, match="before_minutes"):
        await store.create(
            db,
            agent_slug=agents["rcv"]["slug"],
            kind="calendar",
            spec={"account": EMAIL, "before_minutes": bad},
            created_by=None,
        )


async def test_before_minutes_validated(db, agents, keys):
    row, _ = await store.create(
        db,
        agent_slug=agents["rcv"]["slug"],
        kind="calendar",
        spec={"account": EMAIL, "before_minutes": [60, 10, 10.0]},
        created_by=None,
    )
    assert row["spec"]["before_minutes"] == [10, 60]


@pytest.fixture
def share(tmp_path):
    allowed = tmp_path / "allowed"
    (allowed / "in").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    return tmp_path


async def test_file_watch_folder_outside_paths_refused(db, share):
    tag = uuid.uuid4().hex[:8]
    agent = await db.insert(
        "agents",
        {"slug": f"t-fw-{tag}", "name": "f", "enabled": False, "permissions": {"paths": [str(share / "allowed")]}},
    )
    try:
        for folder, message in [(share / "other", "outside"), (share / "allowed" / "nope", "not an existing folder")]:
            with pytest.raises(store.TriggerError, match=message):
                await store.create(
                    db, agent_slug=agent["slug"], kind="file_watch", spec={"folder": str(folder)}, created_by=None
                )
        row, _ = await store.create(
            db,
            agent_slug=agent["slug"],
            kind="file_watch",
            spec={"folder": str(share / "allowed" / "in")},
            created_by=None,
        )
        assert row["spec"]["glob"] == "*" and row["spec"]["folder"].endswith("in")
    finally:
        await db.delete("agents", id=agent["id"])


async def test_manual_has_no_fields(db, agents):
    row, secret = await store.create(db, agent_slug=agents["plain"]["slug"], kind="manual", spec={}, created_by=None)
    assert row["kind"] == "manual" and row["spec"] == {} and secret is None
    with pytest.raises(store.TriggerError, match="Unknown spec field"):
        await store.create(db, agent_slug=agents["plain"]["slug"], kind="manual", spec={"x": 1}, created_by=None)


@pytest.fixture
async def places(db):
    before = await db.setting("notify.places")
    assert not any(p["name"].startswith("t-place") for p in before or []), "a test place is live in notify.places"
    await db.rpc(
        "setting_set",
        p_key="notify.places",
        p_value=[{"name": "t-place-office", "lat": 37.5, "lon": 127.0, "radius_m": 120}],
    )
    yield "t-place-office"
    await db.rpc("setting_set", p_key="notify.places", p_value=before)


async def test_place_trigger_needs_known_place(db, places):
    assert await store._device_spec(db, {"field": "place", "value": places, "on": "enter"}) == {
        "field": "place",
        "value": places,
        "on": "enter",
    }
    with pytest.raises(store.TriggerError, match=r"Unknown place 'nowhere'; add it on Devices → Places"):
        await store._device_spec(db, {"field": "place", "value": "nowhere", "on": "enter"})
    with pytest.raises(store.TriggerError, match="Unknown place"):
        await store._device_spec(db, {"field": "place", "on": "leave"})


@pytest.mark.parametrize("on", [None, "inside", True])
async def test_place_trigger_needs_on(db, places, on):
    spec = {"field": "place", "value": places, **({"on": on} if on is not None else {})}
    with pytest.raises(store.TriggerError, match="spec.on"):
        await store._device_spec(db, spec)


async def test_on_belongs_to_place_only(db):
    with pytest.raises(store.TriggerError, match="spec.on"):
        await store._device_spec(db, {"field": "locked", "value": True, "on": "enter"})


def test_liveness_fields_are_trigger_fields():
    live = {"foreground_app", "network", "battery", "place"}
    assert live <= set(contracts.STATE_FIELDS) and live <= set(store.DEVICE_FIELDS)
    assert "last_input_at" in contracts.STATE_FIELDS and "last_input_at" not in store.DEVICE_FIELDS
    assert "in_use" in store.DEVICE_FIELDS  # the trigger form of last_input_at


async def test_a_trigger_for_another_agent_needs_a_route(db, agents, keys):
    creator, target = agents["plain"], agents["rcv"]
    add = lambda to, by: store.create(db, agent_slug=to["slug"], kind="manual", spec={}, created_by=by)
    await add(creator, creator["id"])  # itself: no route needed
    with pytest.raises(store.TriggerError, match="No route from .* parent or child"):
        await add(target, creator["id"])
    await db.insert("agent_routes", {"from_agent": target["id"], "to_agent": creator["id"]})  # the wrong way round
    with pytest.raises(store.TriggerError, match="No route from"):
        await add(target, creator["id"])
    with pytest.raises(store.TriggerError, match="does not exist"):
        await add(target, str(uuid.uuid4()))
    assert await store.listing(db, target["slug"]) == []
    await db.insert("agent_routes", {"from_agent": creator["id"], "to_agent": target["id"]})
    row, _ = await add(target, creator["id"])
    assert (row["agent_id"], row["created_by"]) == (target["id"], creator["id"])
    await add(target, None)  # the owner


async def test_a_monitor_for_another_agent_needs_the_creators_own_rights(db, agents, keys):
    name, creator, target = f"t-mon-{uuid.uuid4().hex[:8]}", agents["plain"], agents["rcv"]
    await db.insert(
        "mcp_servers", {"name": name, "transport": "stdio", "command": "x", "args": [], "env_keys": [], "enabled": True}
    )
    try:
        await db.update("agents", {"permissions": {"mcp": [name]}}, id=target["id"])
        await db.insert("agent_routes", {"from_agent": creator["id"], "to_agent": target["id"]})
        add = lambda: store.create(
            db,
            agent_slug=target["slug"],
            kind="monitor",
            created_by=creator["id"],
            spec={"server": name, "tool": "value", "every": 60},
        )
        for held, refusal in (
            ({}, "permissions.mcp"),
            ({"mcp": [name], "approval": [f"mcp.{name}.value"]}, "approval"),
        ):
            await db.update("agents", {"permissions": held}, id=creator["id"])
            with pytest.raises(
                store.TriggerError, match=f"'{creator['slug']}'.*{refusal}|{refusal}.*'{creator['slug']}'"
            ):
                await add()
        assert await store.listing(db, target["slug"]) == []
        await db.update("agents", {"permissions": {"mcp": [name]}}, id=creator["id"])
        assert (await add())[0]["agent_id"] == target["id"]
    finally:
        await db.delete("mcp_servers", name=name)


async def test_a_note_is_stored_with_the_trigger(db, agents, keys):
    """The column the event's note comes from; `note_text` is checked without a database
    in test_store_rules.py."""
    slug = agents["plain"]["slug"]
    row, _ = await store.create(
        db, agent_slug=slug, kind="manual", spec={}, created_by=None, note="  check the laptop's disk space  "
    )
    plain, _ = await store.create(db, agent_slug=slug, kind="manual", spec={}, created_by=None)
    assert row["note"] == "check the laptop's disk space" and plain["note"] is None
    assert row["note_by_owner"] is True  # the owner made it; an Agent's stays False even if the Agent is removed
    mine, _ = await store.create(
        db, agent_slug=slug, kind="manual", spec={}, created_by=agents["plain"]["id"], note="read the log"
    )
    assert mine["note_by_owner"] is False
    with pytest.raises(store.TriggerError, match="at most"):
        await store.create(
            db, agent_slug=slug, kind="manual", spec={}, created_by=None, note="x" * (store.NOTE_MAX + 1)
        )
    assert len(await store.listing(db, slug)) == 3  # the refused one wrote nothing


async def test_only_the_creator_or_core_removes_a_trigger(db, agents, keys):
    creator, other = agents["plain"]["id"], agents["rcv"]["id"]
    mine, _ = await store.create(db, agent_slug=agents["plain"]["slug"], kind="manual", spec={}, created_by=creator)
    owners, _ = await store.create(db, agent_slug=agents["plain"]["slug"], kind="manual", spec={}, created_by=None)
    with pytest.raises(store.TriggerError, match="does not wake you"):
        await store.remove(db, mine["id"], by=other)
    with pytest.raises(store.TriggerError, match="made by the owner"):  # it wakes this Agent, the owner made it
        await store.remove(db, owners["id"], by=creator)
    assert len(await store.listing(db, agents["plain"]["slug"])) == 2
    await store.remove(db, mine["id"], by=creator)
    await store.remove(db, owners["id"], by=(await db.core())["id"])
    assert await store.listing(db, agents["plain"]["slug"]) == []


async def test_the_woken_agent_removes_an_agents_trigger(db, agents, keys):
    """The Agent a trigger wakes clears it even when another Agent made it (owner decision 2026-12-27 18:29)."""
    maker, woken = agents["plain"], agents["rcv"]
    await db.insert("agent_routes", {"from_agent": maker["id"], "to_agent": woken["id"]})
    row, _ = await store.create(
        db,
        agent_slug=woken["slug"],
        kind="manual",
        spec={},
        created_by=maker["id"],
        note="this one fires with nothing to do",
    )
    await store.remove(db, row["id"], by=woken["id"])
    assert await store.listing(db, woken["slug"]) == []


async def test_a_parent_makes_a_trigger_for_its_child(db, agents, keys):
    parent, child = agents["plain"], agents["rcv"]
    await db.update("agents", {"parent_id": parent["id"]}, id=child["id"])
    row, _ = await store.create(db, agent_slug=child["slug"], kind="manual", spec={}, created_by=parent["id"])
    assert row["agent_id"] == child["id"]


async def test_an_edit_is_kept_by_the_database(db, agents):
    """store.edit against the real table: spec, note and a fresh position in one write; id, maker and state stay."""
    row, _ = await store.create(
        db, agent_slug=agents["rcv"]["slug"], kind="schedule", spec={"cron": "0 9 * * *"}, created_by=None, note="old"
    )
    await store.set_enabled(db, row["id"], False)
    await store.edit(db, row["id"], {"cron": "30 7 * * 1-5"}, note="new")
    kept = (await db.select("triggers", id=row["id"]))[0]
    assert (kept["spec"]["cron"], kept["note"], kept["note_by_owner"]) == ("30 7 * * 1-5", "new", True)
    assert (kept["enabled"], kept["agent_id"], kept["created_by"]) == (False, agents["rcv"]["id"], None)
    assert kept["problem"] is None
