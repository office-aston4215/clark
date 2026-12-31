"""Core's own tools (D-EN, D-EO, D-EP): only Core has them; each one against the test stack."""

import uuid

import pytest

from clark.agent.tools import tools_for, unknown_approvals
from clark.agent.tools.core import core_tools
from clark.agent.tools.oversight import oversight_tools

CORE_ONLY = {"system_status", "task_tree", "task_cancel", "agent_add", "agent_edit", "route_set", "route_rm"}


class Ctx:
    def __init__(self, db):
        self.db = db


def test_only_core_has_them():
    assert CORE_ONLY <= {t.name for t in tools_for({"permissions": {}, "human_channel": True}, Ctx(None))}
    assert not CORE_ONLY & {t.name for t in tools_for({"permissions": {}, "human_channel": False}, Ctx(None))}


async def _core(db) -> dict:
    (core,) = await db.select("agents", human_channel=True)
    return core


@pytest.mark.db
async def test_system_status_reads_the_snapshot(db):
    tools = {t.name: t for t in oversight_tools(await _core(db), Ctx(db))}
    out = await tools["system_status"].handler({})
    assert (
        out.ok
        and "(system status)" in out.text
        and out.text.split(" begin>>\n", 1)[1].startswith("Emergency stop: ")
        and "Pending approvals: " in out.text
    )
    assert not tools["system_status"].effect


@pytest.mark.db
async def test_task_tree_and_cancel(db):
    core = await _core(db)
    slug = f"t-core-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    own = mixed = None
    try:
        root = await db.insert("tasks", {"agent_id": agent["id"], "title": "root job", "state": "waiting"})
        child = await db.insert("tasks", {"agent_id": agent["id"], "parent_id": root["id"], "title": "child job"})
        tools = {t.name: t for t in oversight_tools(core, Ctx(db))}
        text = (await tools["task_tree"].handler({"task_id": root["id"]})).text
        assert "(task tree)" in text  # titles are outside text: fenced
        tree = text.split(" begin>>\n", 1)[1].splitlines()
        assert tree[0].startswith(root["id"]) and tree[1].startswith("  " + child["id"]) and slug in tree[1]
        out = await tools["task_cancel"].handler({"task_id": root["id"], "reason": "plan changed"})
        assert out.ok and "Cancelled 2 task(s)" in out.text
        again = await tools["task_cancel"].handler({"task_id": root["id"], "reason": "x"})
        assert not again.ok and "is closed" in again.text
        missing = await tools["task_tree"].handler({"task_id": str(uuid.uuid4())})
        assert not missing.ok and "does not exist" in missing.text
        blank = await tools["task_cancel"].handler({"task_id": root["id"], "reason": " "})
        assert not blank.ok  # a database refusal is a refused result, not an exception
        own = await db.insert("tasks", {"agent_id": core["id"], "title": "core's own", "state": "waiting"})
        refused = await tools["task_cancel"].handler({"task_id": own["id"], "reason": "x"})
        assert not refused.ok and "yours" in refused.text
        # an open task of Core's under another Agent's task: cancelling the tree would end Core's run too
        mixed = await db.insert("tasks", {"agent_id": agent["id"], "title": "mixed root", "state": "waiting"})
        await db.insert("tasks", {"agent_id": core["id"], "parent_id": mixed["id"], "title": "core's sub"})
        refused = await tools["task_cancel"].handler({"task_id": mixed["id"], "reason": "x"})
        assert not refused.ok and "yours" in refused.text
        assert (await db.select("tasks", id=mixed["id"]))[0]["state"] == "waiting"
    finally:
        if mixed:
            await db.delete("tasks", parent_id=mixed["id"])
        if own:
            await db.delete("tasks", id=own["id"])
        await db.delete("agents", id=agent["id"])


@pytest.mark.db
async def test_agent_tools_write_as_core(db):
    core = await _core(db)
    slug, other = (f"t-core-{uuid.uuid4().hex[:8]}" for _ in range(2))
    tools = {t.name: t for t in core_tools(core, Ctx(db), unknown_approvals)}
    await db.insert("agents", {"slug": other, "name": other, "enabled": False})
    try:
        out = await tools["agent_add"].handler(
            {"slug": slug, "name": "Helper", "model": "anthropic/claude-opus-4-5", "permissions": {"memory": "none"}}
        )
        assert out.ok, out.text
        (row,) = await db.select("agents", slug=slug)
        assert (row["created_by"], row["name"], row["model"]) == (
            "core",
            "Helper",
            {"provider": "anthropic", "model": "claude-opus-4-5"},
        )
        assert (await tools["agent_edit"].handler({"slug": slug, "enabled": False})).ok
        assert (await db.select("agents", slug=slug))[0]["enabled"] is False
        refused = await tools["agent_edit"].handler({"slug": other, "name": "x"})
        assert not refused.ok and "only the Agents it created" in refused.text
        bad = await tools["agent_add"].handler({"slug": f"{slug}-b", "permissions": {"memory": "none", "bash": True}})
        assert not bad.ok and "permissions.bash is above" in bad.text
        assert await db.select("agents", slug=f"{slug}-b") == []
        bad_model = await tools["agent_add"].handler({"slug": f"{slug}-c", "model": "nonsense"})
        assert not bad_model.ok and "provider/model" in bad_model.text
        assert (await tools["route_set"].handler({"from": other, "to": slug})).ok
        assert len(await db.select("agent_routes", to_agent=row["id"])) == 1
        assert (await tools["route_rm"].handler({"from": other, "to": slug})).ok
        assert await db.select("agent_routes", to_agent=row["id"]) == []
    finally:
        for s in (slug, other):
            await db.delete("agents", slug=s)


@pytest.mark.db
async def test_agent_tools_refuse_an_approval_name_no_tool_has(db):
    core = await _core(db)
    slug = f"t-core-{uuid.uuid4().hex[:8]}"
    tools = {t.name: t for t in core_tools(core, Ctx(db), unknown_approvals)}
    own = (core["permissions"] or {}).get("approval", [])  # D-EN: a child keeps Core's own

    def asks(*names: str) -> dict:
        return {"slug": slug, "permissions": {"memory": "none", "approval": [*own, *names]}}

    try:
        bad = await tools["agent_add"].handler(asks("gmail.send"))
        assert not bad.ok and "No tool is named gmail.send" in bad.text
        assert await db.select("agents", slug=slug) == []
        assert (await tools["agent_add"].handler(asks("gmail_send"))).ok
        bad = await tools["agent_edit"].handler(asks("gmail_send", "nope"))
        assert not bad.ok and "No tool is named nope" in bad.text
        await db.update("agents", {"permissions": asks("gmail_send", "old.name")["permissions"]}, slug=slug)
        out = await tools["agent_edit"].handler(asks("gmail_send", "old.name"))
        assert out.ok, out.text  # what is stored may stay
    finally:
        await db.delete("agents", slug=slug)
