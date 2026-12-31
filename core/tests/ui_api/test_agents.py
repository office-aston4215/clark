"""The Agents page's ops and views against the real tables (marker db)."""

import base64
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from clark.agent.tools import unknown_approvals
from clark.protocol import seal, ui
from clark.trigger import store
from clark.ui_api import agents as page
from clark.ui_api import ops, views

pytestmark = pytest.mark.db
CALLER = ops.Caller(str(uuid.uuid4()), "windows")


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


@pytest.fixture
async def slug(db):
    slug = f"t-ui-{uuid.uuid4().hex[:8]}"
    yield slug
    for row in await db.select("agents", slug=slug):
        await db.delete("agents", id=row["id"])


async def test_agent_add_edit_view_rm(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False, "system_prompt": "p"})).ok
    edited = await call(
        db,
        "agent.edit",
        slug=slug,
        values={"model": {"provider": "anthropic", "model": "m"}, "permissions": {"bash": True}},
    )
    assert edited.ok, edited.message
    listed = await views.VIEWS["agents"].read(db, {})
    assert {"slug": slug, "model": "anthropic/m", "enabled": False} == {
        k: v
        for k, v in next(a for a in listed["agents"] if a["slug"] == slug).items()
        if k in ("slug", "model", "enabled")
    }
    one = await views.VIEWS["agent"].read(db, {"slug": slug})
    assert one["agent"]["system_prompt"] == "p" and one["agent"]["permissions"] == {"bash": True}
    bad = await call(db, "agent.edit", slug=slug, values={"permissions": {"nope": 1}})
    assert bad.code == "refused"
    for refused in (
        {"provider": "claude_sdk", "model": "m"},
        {"provider": "anthropic", "model": "m", "base_url": "http://h/v1", "credential": "lan"},
        {"provider": "openai", "model": "m", "base_url": "http://h/v1"},
    ):
        assert not (await call(db, "agent.edit", slug=slug, values={"model": refused})).ok
    own = {"provider": "openai", "model": "llama", "base_url": "http://h/v1", "credential": "lan"}
    assert (await call(db, "agent.edit", slug=slug, values={"model": own})).ok
    assert (await db.select("agents", slug=slug))[0]["model"] == own
    assert (await call(db, "agent.edit", slug="no-such-agent", values={})).code == "refused"
    core = await db.core()
    assert (await call(db, "agent.rm", slug=core["slug"])).code == "refused"
    assert (await call(db, "agent.rm", slug=slug)).ok
    assert await db.select("agents", slug=slug) == []


async def test_groups_and_routes(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    name = f"g-{uuid.uuid4().hex[:6]}"
    try:
        assert (await call(db, "group.add", name=name, duty="d", manager=slug)).ok
        assert (await call(db, "agent.edit", slug=slug, values={"group": name})).ok
        group = next(g for g in (await views.VIEWS["agents"].read(db, {}))["groups"] if g["name"] == name)
        assert (group["manager"], group["members"]) == (slug, [slug])
        assert (await call(db, "group.edit", name=name, manager="")).ok
        core = (await db.core())["slug"]
        assert (await call(db, "route.add", from_slug=slug, to_slug=core)).ok
        assert (await views.VIEWS["agent"].read(db, {"slug": slug}))["routes_to"] == [core]
        assert (await call(db, "route.rm", from_slug=slug, to_slug=core)).ok
    finally:
        assert (await call(db, "group.rm", name=name)).ok


async def test_triggers_and_the_sealed_secret(db, slug, monkeypatch):
    kept: dict[str, str] = {}
    monkeypatch.setattr(store.keyring, "set_password", lambda svc, name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(store.keyring, "delete_password", lambda svc, name: kept.pop(name))
    monkeypatch.setattr(page.keyring, "get_password", lambda svc, name: kept.get(name))
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    added = await call(db, "trigger.add", agent=slug, kind="webhook")
    trigger = added.data["id"]
    secret = kept[store.secret_name(trigger)]
    assert added.data["url"].endswith(f"/w/{trigger}") and secret not in str(added)
    key = seal.private_raw(seal.X25519PrivateKey.generate())
    sealed = await call(db, "trigger.secret", id=trigger, key=seal.public_of(key))
    assert seal.unseal(key, sealed.data["sealed"]) == secret
    with pytest.raises(seal.Unsealable):  # only the asking key opens it
        seal.unseal(bytes(32), sealed.data["sealed"])
    audit = await db.select("audit_log", action="trigger.secret", target=trigger)
    assert audit and secret not in str(audit)
    assert (await call(db, "trigger.secret", id=trigger, key=base64.b64encode(b"x").decode())).code == "invalid"
    assert (await call(db, "trigger.disable", id=trigger)).ok
    assert (await views.VIEWS["agent"].read(db, {"slug": slug}))["triggers"][0]["enabled"] is False
    assert (await call(db, "trigger.add", agent=slug, kind="schedule", spec={"cron": "bad"})).code == "refused"
    manual = (await call(db, "trigger.add", agent=slug, kind="manual")).data["id"]
    assert (await call(db, "trigger.fire", id=manual, body="go")).ok
    assert (await call(db, "trigger.rm", id=trigger)).ok and kept == {}


async def test_tasks_and_events(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    agent = (await db.select("agents", slug=slug))[0]
    root = await db.insert("tasks", {"agent_id": agent["id"], "title": "root job"})
    await db.insert("tasks", {"agent_id": agent["id"], "parent_id": root["id"], "title": "child job"})
    assert (await call(db, "task.note", id=root["id"], text="use blue")).ok
    assert "is not closed" in (await call(db, "task.retry", id=root["id"])).message
    assert (await call(db, "task.cancel", id=root["id"], reason="plan changed")).ok
    assert {t["state"] for t in await db.select("tasks", agent_id=agent["id"])} == {"failed"}  # both, the child too
    retried = await call(db, "task.retry", id=root["id"], note="smaller")
    assert retried.ok and (await db.select("tasks", id=retried.data["id"]))[0]["state"] == "open"
    event = await db.insert(
        "events", {"agent_id": agent["id"], "source": "s", "body": "b", "dedup_key": str(uuid.uuid4())}
    )
    assert [e["id"] for e in (await views.VIEWS["agent"].read(db, {"slug": slug}))["events"]] == [event["id"]]
    assert "no task waiting" in (await call(db, "event.retry", id=event["id"])).message
    assert (await call(db, "event.drop", id=event["id"])).ok
    assert (await views.VIEWS["agent"].read(db, {"slug": slug}))["events"] == []


async def test_usage_and_pages(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    agent = (await db.select("agents", slug=slug))[0]
    used = {"agent_id": agent["id"], "provider": "anthropic", "model": "m"}
    await db.insert("usage", {**used, "input": 3, "output": 4, "cache_read": 10, "cache_write": 2})
    await db.insert("usage", {**used, "input": 1, "output": 1})
    await db.insert("usage", {**used, "input": 9, "output": 9, "at": "2020-01-01T00:00:00+00:00"})  # too old
    usage = (await call(db, "usage.page", agent=slug)).data
    assert usage["totals"] == [{"model": "anthropic/m", "input": 16, "output": 5}] and usage["sessions"] == 0
    assert len(usage["days"]) == 30 and usage["days"][-1]["tokens"] == 21
    session = await db.insert(
        "sessions", {"agent_id": agent["id"], "provider": "anthropic", "model": "m", "state": "done"}
    )
    await db.insert("transcript_items", {"session_id": session["id"], "role": "user", "content": {"text": "hi"}})
    assert [s["id"] for s in (await call(db, "sessions.page", agent=slug)).data["sessions"]] == [session["id"]]
    assert len((await call(db, "transcript.page", session=session["id"])).data["items"]) == 1
    assert (await call(db, "approvals.page", agent=slug)).data == {
        "approvals": [],
        "total": 0,
        "decided": 0,
        "approved": 0,
        "declined": 0,
    }
    for row in await db.select("usage", agent_id=agent["id"]):
        await db.delete("usage", id=row["id"])


async def test_a_transcript_page_carries_its_calls(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    agent = (await db.select("agents", slug=slug))[0]
    session = await db.insert(
        "sessions", {"agent_id": agent["id"], "provider": "anthropic", "model": "m", "state": "open"}
    )
    first, second = [
        await db.insert("tool_calls", {"session_id": session["id"], "tool": t, "effect": False}) for t in ("a", "b")
    ]
    for c in (first, second):
        await db.insert(
            "transcript_items",
            {
                "session_id": session["id"],
                "role": "tool_call",
                "content": {"id": c["tool"], "name": c["tool"], "args": {}, "call": c["id"]},
            },
        )

    async def ids(**args):
        data = (await call(db, "transcript.page", session=session["id"], limit=1, **args)).data
        return data["items"][-1]["id"], {c["id"] for c in data["tool_calls"]}

    last, seen = await ids()
    assert seen == {first["id"]}
    assert (await ids(after=last))[1] == {second["id"]}
    assert (await ids(after=last, calls=[first["id"]]))[1] == {first["id"], second["id"]}


def test_an_agents_state_and_description():
    assert page.state(False, ["running"], 1) == "off"
    assert page.state(True, ["running"], 1) == "needs_you"
    assert page.state(True, ["open", "waiting", "running"], 0) == "running"
    assert page.state(True, ["open", "waiting"], 0) == "waiting"
    assert page.state(True, ["open"], 0) == "queued" and page.state(True, [], 0) == "idle"
    assert page.state(True, ["running"], 0, until="2026-12-22T00:00:00+00:00") == "limited"
    assert page.state(True, ["open"], 0, model=False) == "no_model"
    assert page.description({"system_prompt": "\n  Reads mail \nsecond"}) == "Reads mail"
    assert page.description({"system_prompt": ""}) == ""


async def test_the_list_says_what_each_agent_is_doing(db, slug):
    values = {"system_prompt": "Reads mail\nmore", "model": {"provider": "local", "model": "m"}}  # no model: "no_model"
    assert (await call(db, "agent.add", slug=slug, values=values)).ok
    agent = (await db.select("agents", slug=slug))[0]
    task = await db.insert("tasks", {"agent_id": agent["id"], "title": "sort the inbox", "state": "running"})
    row = next(a for a in (await views.VIEWS["agents"].read(db, {}))["agents"] if a["slug"] == slug)
    assert (row["description"], row["state"], row["activity"], row["today"]) == (
        "Reads mail",
        "running",
        "sort the inbox",
        1,
    )
    await db.insert(
        "approvals", {"agent_id": agent["id"], "task_id": task["id"], "tool": "gmail.send", "summary": "Send: hi"}
    )
    one = await views.VIEWS["agent"].read(db, {"slug": slug})
    assert one["agent"]["state"] == "needs_you" and one["tasks"][0]["title"] == "sort the inbox"
    approvals = (await call(db, "approvals.page", agent=slug)).data
    assert (len(approvals["approvals"]), approvals["total"], approvals["approved"]) == (1, 1, 0)
    assert (await call(db, "sessions.page", agent=slug)).data == {"sessions": [], "total": 0}
    (asked,) = await db.select("approvals", agent_id=agent["id"])
    for state in ("failed", "outcome_unknown"):
        await db.update("approvals", {"state": state}, id=asked["id"])
        assert (await call(db, "approvals.page", agent=slug)).data["approved"] == 1  # approved, whatever became of it
        seen = (await views.VIEWS["agent"].read(db, {"slug": slug}))["agent"]["approvals_seen"]
        assert seen != one["agent"]["approvals_seen"]
        one["agent"]["approvals_seen"] = seen


async def test_a_task_is_stalled_by_its_heartbeat_not_by_an_old_report(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    agent = (await db.select("agents", slug=slug))[0]
    row = {"agent_id": agent["id"], "state": "running"}
    await db.insert("tasks", {**row, "title": "lives", "stall_reported": True})
    await db.insert("tasks", {**row, "title": "silent", "heartbeat_at": "2020-01-01T00:00:00+00:00"})
    tasks = (await views.VIEWS["agent"].read(db, {"slug": slug}))["tasks"]
    assert {t["title"]: t["stalled"] for t in tasks} == {"lives": False, "silent": True}


async def test_a_stalled_task_is_a_problem_and_not_work(db, slug):
    values = {"model": {"provider": "local", "model": "m"}}
    assert (await call(db, "agent.add", slug=slug, values=values)).ok
    agent = (await db.select("agents", slug=slug))[0]
    task = await db.insert(
        "tasks",
        {"agent_id": agent["id"], "title": "silent", "state": "running", "heartbeat_at": "2020-01-01T00:00:00+00:00"},
    )

    async def shown():
        row = next(a for a in (await views.VIEWS["agents"].read(db, {}))["agents"] if a["slug"] == slug)
        return row["state"], row["problems"]

    assert await shown() == ("idle", ["“silent” has stalled"])
    await db.insert("tasks", {"agent_id": agent["id"], "title": "lives", "state": "running"})
    assert await shown() == ("running", ["“silent” has stalled"])
    await db.delete("tasks", id=task["id"])
    assert await shown() == ("running", [])


async def test_null_clears_model_and_workspace(db, slug):
    values = {
        "enabled": False,
        "model": {"provider": "anthropic", "model": "m"},
        "workspace": "C:/x",
        "system_prompt": "p",
    }
    assert (await call(db, "agent.add", slug=slug, values=values)).ok
    assert (await call(db, "agent.edit", slug=slug, values={"name": "n"})).ok
    assert (await db.select("agents", slug=slug))[0]["workspace"] == "C:/x"  # absent: unchanged
    assert (await call(db, "agent.edit", slug=slug, values={"model": None, "workspace": None})).ok
    (row,) = await db.select("agents", slug=slug)
    assert (row["model"], row["workspace"], row["system_prompt"]) == (None, None, "p")


async def test_a_limited_or_keyless_agent_says_so(db, slug, monkeypatch):
    assert (await call(db, "agent.add", slug=slug, values={"model": {"provider": "anthropic", "model": slug}})).ok
    agent = (await db.select("agents", slug=slug))[0]

    async def usable(self, provider):
        return keys

    monkeypatch.setattr(page.KeyStore, "usable", usable)
    monkeypatch.setattr(page, "has_value", lambda key: True)
    keys = [SimpleNamespace(id="k1"), SimpleNamespace(id="k2")]
    soon, later = ((datetime.now(UTC) + timedelta(hours=h)).isoformat() for h in (1, 2))

    async def shown():
        return (await views.VIEWS["agent"].read(db, {"slug": slug}))["agent"]

    limit = {"provider": "anthropic", "model": slug, "reason": "limit"}
    try:
        await db.insert("model_limits", {**limit, "credential": "k1", "until": later})
        assert (await shown())["state"] == "idle"  # k2 is free
        await db.insert("model_limits", {**limit, "credential": "k2", "until": soon})
        one = await shown()
        assert one["state"] == "limited" and datetime.fromisoformat(one["until"]) == datetime.fromisoformat(soon)
        keys = []
        assert (await shown())["problems"] == ["no usable key"]
        keyless = {"provider": "local", "model": slug}  # no key of Clark's: its limit is under ""
        assert (await call(db, "agent.edit", slug=slug, values={"model": keyless})).ok
        assert (await shown())["state"] == "idle"
        await db.insert("model_limits", {**limit, **keyless, "credential": "", "until": soon})
        one = await shown()
        assert (one["state"], one["problems"]) == ("limited", [])
        assert (await shown())["last"] is None
        await db.insert(
            "usage", {"agent_id": agent["id"], "provider": "anthropic", "model": "m", "input": 1, "output": 1}
        )
        assert (await shown())["last"]
    finally:
        await db.delete("model_limits", model=slug)
        await db.delete("usage", agent_id=agent["id"])


async def test_an_approval_names_a_real_tool(db, slug):
    name = f"t{uuid.uuid4().hex[:8]}"
    server = await db.insert(
        "mcp_servers",
        {
            "name": name,
            "transport": "stdio",
            "command": "x",
            "enabled": False,
            "tool_pins": {"echo": {"hash": "0", "description": ""}},
        },
    )
    try:
        good = {"permissions": {"approval": ["gmail_send", f"mcp.{name}.echo"]}}
        assert (await call(db, "agent.add", slug=slug, values={"enabled": False, **good})).ok
        for bad in ("gmail.send", f"mcp.{name}.nope", "mcp.gone.x"):
            out = await call(db, "agent.edit", slug=slug, values={"permissions": {"approval": [bad]}})
            assert out.code == "refused" and bad in out.message
        await db.update("mcp_servers", {"tool_pins": {}}, id=server["id"])  # the tool went away
        kept = {"permissions": {"approval": [f"mcp.{name}.echo"], "web": True}}
        assert (await call(db, "agent.edit", slug=slug, values=kept)).ok  # what is stored may stay
    finally:
        await db.delete("mcp_servers", id=server["id"])


async def test_a_transcript_page_can_be_read_from_its_end(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False})).ok
    agent = (await db.select("agents", slug=slug))[0]
    session = await db.insert(
        "sessions", {"agent_id": agent["id"], "provider": "anthropic", "model": "m", "state": "open"}
    )
    for n in range(5):
        await db.insert("transcript_items", {"session_id": session["id"], "role": "user", "content": {"text": str(n)}})

    async def page(**args):
        return (await call(db, "transcript.page", session=session["id"], limit=2, **args)).data["items"]

    newest = await page(before=2**63 - 1)
    assert [i["content"]["text"] for i in newest] == ["3", "4"]
    assert [i["content"]["text"] for i in await page(before=newest[0]["id"])] == ["1", "2"]
    assert not (await call(db, "transcript.page", session=session["id"], after=1, before=9)).ok


async def test_the_list_draws_the_tree(db, slug):
    core = await db.core()
    await db.insert("agents", {"slug": slug, "name": slug, "enabled": False, "parent_id": core["id"]})
    listed = {a["slug"]: a["routes_to"] for a in (await views.VIEWS["agents"].read(db, {}))["agents"]}
    assert core["slug"] in listed[slug] and slug in listed[core["slug"]]
    assert (await views.VIEWS["agent"].read(db, {"slug": slug}))[
        "routes_to"
    ] == []  # the route editor holds routes only


async def test_the_native_agents_are_valid(db):
    slugs = (
        "intelligence-director",
        "device-manager",
        "pc-agent",
        "phone-agent",
        "information-manager",
        "secretariat-director",
        "financial-manager",
        "schedule-manager",
        "rnd-director",
        "research-manager",
        "advisor",
        "research-agent",
        "system-manager",
    )
    rows = [a for a in (await views.VIEWS["agents"].read(db, {}))["agents"] if a["slug"] in slugs]
    assert len(rows) == 13 and not any("invalid permissions" in p for a in rows for p in a["problems"])
    for a in await db.select("agents", in_={"slug": [r["slug"] for r in rows]}):
        # every approval names a real tool
        assert await unknown_approvals(db, {"permissions": a["permissions"]}) is None


async def test_the_tool_list_names_what_an_agent_holds(db, slug):
    assert (await call(db, "agent.add", slug=slug, values={"enabled": False, "permissions": {"web": True}})).ok
    tools = {t["name"]: t for t in (await call(db, "agent.tools", slug=slug)).data["tools"]}
    assert tools["web_search"]["held"] and not tools["gmail_send"]["held"] and tools["gmail_send"]["effect"]
    assert "task_done" not in tools and "approval_decide" not in tools
    assert not await unknown_approvals(db, {"permissions": {"approval": list(tools)}})
