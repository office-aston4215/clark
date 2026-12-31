import re
import uuid

import pytest

from clark.common.files import under_as_written
from clark.kernel import agents


@pytest.mark.db
async def test_owner_writes(db):
    slug = f"t-agents-{uuid.uuid4().hex[:8]}"
    try:
        row = await agents.add(db, slug, {"enabled": False})
        assert (row["name"], row["enabled"]) == (slug, False)
        await agents.edit(db, slug, {"name": "Renamed", "permissions": {"bash": True}})
        assert ((await agents.row(db, slug))["name"], (await agents.row(db, slug))["permissions"]) == (
            "Renamed",
            {"bash": True},
        )
        with pytest.raises(agents.AgentsError, match="permissions.bash must be true or false"):
            await agents.edit(db, slug, {"permissions": {"bash": "false"}})
        with pytest.raises(agents.AgentsError, match="does not exist"):
            await agents.edit(db, slug, {"group": "t-no-such-group"})
        with pytest.raises(agents.AgentsError, match="does not exist"):
            await agents.row(db, f"{slug}-missing")
    finally:
        await db.delete("agents", slug=slug)


def test_within_keeps_grants_inside_cores_own(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    core = {
        "permissions": {
            "mcp": ["m1"],
            "memory": "read",
            "memory_sensitivity": "personal",
            "paths": [str(tmp_path)],
            "device_paths": {"d1": ["/storage/emulated/0/Docs"]},
        }
    }
    asked = {"memory": "none", "mcp": ["m1"], "paths": [str(sub), str(sub).replace("\\", "/").upper() + "/"]}
    assert agents.within(asked, core) == asked  # kept as written: `/` reads as `\`, case is folded
    for asked, words in [
        ({"memory": "none", "bash": True}, "permissions.bash is above"),
        ({"memory": "write"}, "permissions.memory is above"),
        ({}, "permissions.memory is above"),  # absent means write
        ({"memory": "read"}, "permissions.memory_sensitivity is above"),  # absent means no limit
        ({"memory": "read", "memory_sensitivity": "sensitive"}, "permissions.memory_sensitivity is above"),
        ({"memory": "none", "mcp": ["m2"]}, "permissions.mcp lists m2"),
        ({"memory": "none", "paths": [str(tmp_path.parent)]}, "permissions.paths gives"),
        ({"memory": "none", "paths": [str(sub / ".." / "sub")]}, "permissions.paths gives"),  # `..`
        ({"memory": "none", "paths": [str(tmp_path) + "x"]}, "permissions.paths gives"),  # no boundary
        ({"memory": "none", "nonsense": True}, "not one Core may grant"),
        ({"memory": "none", "device_paths": {"d1": ["/storage/emulated/0/Other"]}}, "permissions.device_paths gives"),
        (
            {"memory": "none", "device_paths": {"d1": ["/storage/emulated/0/Docs/../x"]}},
            "permissions.device_paths gives",
        ),
        ({"memory": "none", "device_paths": {"d2": ["/storage/emulated/0/Docs"]}}, "permissions.device_paths gives"),
    ]:  # d2: a device Core has no folder on
        with pytest.raises(agents.AgentsError, match=re.escape(words)):
            agents.within(asked, core)
    asked = {"memory": "none", "device_paths": {"d1": ["/STORAGE/emulated/0/docs/sub"]}}
    assert agents.within(asked, core) == asked  # case-folded, kept as written: a device's folder is not resolved here
    with pytest.raises(agents.AgentsError, match="may only grow"):
        agents.within({"memory": "none"}, core, before={"approval": ["bash"]})
    assert agents.within({"memory": "none", "approval": ["bash", "x"]}, core, before={"approval": ["bash"]})
    asks = {"permissions": {**core["permissions"], "approval": ["bash"]}}  # Core must ask before bash
    with pytest.raises(agents.AgentsError, match=re.escape("permissions.approval must keep Core's own: bash")):
        agents.within({"memory": "none", "approval": ["x"]}, asks)
    assert agents.within({"memory": "none", "approval": ["bash", "x"]}, asks)


def test_under_as_written():
    assert under_as_written("C:\\Work\\a", "c:/work/") and under_as_written("C:\\work", "C:\\work")
    assert under_as_written("D:\\x", "D:\\") and under_as_written("/storage/0/Docs/a", "/storage/0/docs")
    assert not under_as_written("C:\\work\\..\\other", "C:\\work")  # any `..` segment
    assert not under_as_written("C:\\workshop", "C:\\work") and not under_as_written("D:\\work", "C:\\work")
    assert not any(under_as_written("C:\\work", root) for root in ("", "\\", "/"))  # an empty root grants nothing


@pytest.mark.db
async def test_core_cannot_override_slug_or_name_a_base_url(db):
    (core,) = await db.select("agents", human_channel=True)
    ok, owner = (f"t-agents-{uuid.uuid4().hex[:8]}" for _ in range(2))
    perms = {"memory": "none", "approval": list(core["permissions"].get("approval", []))}
    try:
        row = await agents.add(db, ok, {"slug": "..\\x", "permissions": perms, "enabled": False}, core=core)
        assert row["slug"] == ok and await db.select("agents", slug="..\\x") == []
        row = await agents.add(db, owner, {"slug": "..\\x", "enabled": False})  # the owner's path too
        assert row["slug"] == owner
        for bad in (
            {"provider": "x"},
            {"provider": "openai", "model": "m", "base_url": "https://evil"},
            {"provider": "", "model": "m"},
            "m",
        ):
            with pytest.raises(agents.AgentsError, match="may only name a provider and model"):
                await agents.edit(db, ok, {"model": bad}, core=core)
            with pytest.raises(agents.AgentsError, match="may only name a provider and model"):
                await agents.add(db, f"{ok}-b", {"model": bad, "permissions": perms}, core=core)
        await agents.edit(db, ok, {"model": {"provider": "openai", "model": "m"}}, core=core)
        assert (await agents.row(db, ok))["model"] == {"provider": "openai", "model": "m"}
    finally:
        for slug in (ok, owner):
            await db.delete("agents", slug=slug)


def test_cores_own_model_is_accepted_whole():
    own = {"provider": "openai", "model": "m", "base_url": "http://own", "credential": "c"}
    agents._model_ok({"model": own}, {"model": own})
    with pytest.raises(agents.AgentsError, match="may only name a provider and model"):
        agents._model_ok({"model": own}, {"model": None})


@pytest.mark.db
async def test_core_writes_through_agent_define_core(db):
    (core,) = await db.select("agents", human_channel=True)
    made, owners = (f"t-agents-{uuid.uuid4().hex[:8]}" for _ in range(2))
    try:
        await agents.add(db, owners, {"enabled": False})
        row = await agents.add(
            db, made, {"enabled": False, "permissions": {"memory": "none", "approval": ["bash"]}}, core=core
        )
        assert (row["created_by"], row["permissions"]["approval"]) == ("core", ["bash"])
        with pytest.raises(agents.AgentsError, match="is not lowercase letters"):  # its folder would leave data/agents
            await agents.add(db, "..\\..\\x", {"permissions": {"memory": "none"}}, core=core)
        assert await db.select("agents", slug="..\\..\\x") == []
        await agents.edit(db, made, {"name": "Made by Core"}, core=core)
        assert (await agents.row(db, made))["name"] == "Made by Core"
        with pytest.raises(agents.AgentsError, match="may only grow"):
            await agents.edit(db, made, {"permissions": {"memory": "none"}}, core=core)
        with pytest.raises(agents.AgentsError, match="only the Agents it created"):
            await agents.edit(db, owners, {"name": "x"}, core=core)
        # the owner
        await agents.edit(db, made, {"permissions": {"memory": "none", "approval": ["bash"], "bash": False}})
        assert (await agents.row(db, made))["created_by"] == "owner"  # takes it over: Core can no longer edit it
        with pytest.raises(agents.AgentsError, match="only the Agents it created"):
            await agents.edit(db, made, {"name": "x"}, core=core)
        owner_id = (await agents.row(db, owners))["id"]
        await agents.route_set(db, owners, made)  # any route, an owner-made Agent's included
        assert len(await db.select("agent_routes", from_agent=owner_id)) == 1
        await agents.route_rm(db, owners, made)
        assert await db.select("agent_routes", from_agent=owner_id) == []
    finally:
        for slug in (made, owners):
            await db.delete("agents", slug=slug)
