"""Agents and routes: the one write path of the Agents page and Core's tools (D-EN). The owner writes the rows
directly; Core writes through `agent_define_core`, which checks Core's rules again in the database."""

import re

from clark.common.files import PathRefused, inside, under_as_written
from clark.common.text import printable
from clark.kernel import permissions
from clark.kernel.db import Db


class AgentsError(ValueError):
    """A refusal in words for the owner or the model."""


# The permissions Core may grant, each bounded by its own: the same keys `agent_define_core` accepts.
CORE_KEYS = (
    "bash",
    "web",
    "memory",
    "google_accounts",
    "devices",
    "credentials",
    "mcp",
    "paths",
    "approval",
    "device_paths",
    "memory_sensitivity",
)
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")  # the workspace is data/agents/<slug>: a Core-made slug stays inside it
LISTS = ("google_accounts", "devices", "credentials", "mcp")
MEMORY_RANK = {"none": 0, "read": 1, "write": 2}


def _shown(text: str) -> str:
    return printable(text, newlines=False)


def below(rows: list[dict], agent_id: str) -> set[str]:
    """The ids of every Agent under one in the tree (`rows`: all of them); not its own."""
    found: set[str] = set()
    level = {agent_id}
    while level := {a["id"] for a in rows if a["parent_id"] in level} - found:
        found |= level
    return found


def above(rows: list[dict], agent_id: str) -> set[str]:
    """The ids of an Agent's superiors, Core always among them."""
    parent = {a["id"]: a["parent_id"] for a in rows}
    found = {a["id"] for a in rows if a["human_channel"]}
    up = parent.get(agent_id)
    while up and up not in found:
        found.add(up)
        up = parent.get(up)
    return found


async def row(db: Db, slug: str) -> dict:
    rows = await db.select("agents", slug=slug)
    if not rows:
        raise AgentsError(f"Agent '{_shown(slug)}' does not exist.")
    return rows[0]


async def group_id(db: Db, name: str) -> str:
    rows = await db.select("agent_groups", name=name)
    if not rows:
        raise AgentsError(f"Group '{_shown(name)}' does not exist. The Agents page lists the groups.")
    return rows[0]["id"]


async def _columns(db: Db, values: dict) -> dict:
    """`values` as columns: permissions checked, a group name (`""` clears it) as `group_id`."""
    values = dict(values)
    if "permissions" in values:
        try:
            permissions.validate(values["permissions"])
        except permissions.PermissionsError as e:
            raise AgentsError(str(e)) from None
    if "group" in values:
        name = values.pop("group")
        values["group_id"] = await group_id(db, name) if name else None
    return values


def within(granted: dict, core: dict, before: dict | None = None) -> dict:
    """D-EN: what Core grants stays inside its own rights (`core` is its row), and an edit keeps every approval
    (`before`: the old permissions), and every tool Core must ask the owner for stays asked for. Returns `granted`
    as given: paths are compared as written, as `agent_define_core` compares them."""
    own = core.get("permissions") or {}
    for key in granted:
        if key not in CORE_KEYS:
            raise AgentsError(f"permissions.{key} is not one Core may grant.")
    for key in ("bash", "web"):
        if granted.get(key) is True and own.get(key) is not True:
            raise AgentsError(f"permissions.{key} is above Core's own.")
    if MEMORY_RANK[granted.get("memory", "write")] > MEMORY_RANK[permissions.memory_level(core) or "none"]:
        raise AgentsError("permissions.memory is above Core's own (absent means write).")
    every = permissions.SENSITIVITIES
    if granted.get("memory", "write") != "none" and (
        len(permissions.memory_sees({"permissions": granted}) or every) > len(permissions.memory_sees(core) or every)
    ):
        raise AgentsError("permissions.memory_sensitivity is above Core's own (absent means no limit).")
    for key in LISTS:
        if extra := set(granted.get(key, [])) - set(permissions.strings(core, key)):
            raise AgentsError(
                f"permissions.{key} lists {', '.join(sorted(map(_shown, extra)))}, which Core does not have."
            )
    roots = permissions.allowed_paths(core)
    for path in granted.get("paths", []):
        if not any(under_as_written(path, root) for root in roots):
            raise AgentsError(
                f"permissions.paths gives {_shown(path)}, which is not one of Core's folders or under "
                "one as written (no '..', no other spelling of the folder)."
            )
        try:
            inside(path, roots)  # resolved as well: a link under Core's folder may lead out of it
        except PathRefused as e:
            raise AgentsError(f"{e} of Core.") from None
    own_folders = permissions.allowed_device_paths(core)
    for device, folders in (granted.get("device_paths") or {}).items():
        for folder in folders:
            if not any(under_as_written(folder, root) for root in own_folders.get(device, [])):
                raise AgentsError(
                    f"permissions.device_paths gives {_shown(folder)} on {_shown(device)}, outside Core's own."
                )
    if before is not None and (
        kept := set(permissions.approval_required({"permissions": before})) - set(granted.get("approval", []))
    ):
        raise AgentsError(f"permissions.approval may only grow: keep {', '.join(sorted(kept))}.")
    if missing := set(permissions.approval_required(core)) - set(granted.get("approval", [])):
        raise AgentsError(f"permissions.approval must keep Core's own: {', '.join(sorted(missing))}.")
    return granted


def _model_ok(values: dict, core: dict) -> None:
    """A Core-written model is Core's own or only a provider and a model: a `base_url` or credential in it would
    send a keyring secret anywhere (the twin of the check in `agent_define_core`)."""
    if "model" not in values or values["model"] == core.get("model"):
        return
    m = values["model"]
    if not (
        isinstance(m, dict) and set(m) == {"provider", "model"} and all(isinstance(v, str) and v for v in m.values())
    ):
        raise AgentsError("model may only name a provider and model, or be Core's own.")


async def add(db: Db, slug: str, values: dict, core: dict | None = None) -> dict:
    """A new Agent: the owner's, or Core's (`core`: its row), whose rights bound what it grants."""
    if core is not None and not SLUG.fullmatch(slug):
        raise AgentsError(
            f"Slug '{_shown(slug)}' is not lowercase letters, digits, - and _ (the Agent's folder is "
            "data/agents/<slug>)."
        )
    values = await _columns(db, values)
    if core is None:
        return await db.insert("agents", {"name": slug, **values, "slug": slug})
    _model_ok(values, core)
    values["permissions"] = within(values.get("permissions", {}), core)
    return await db.rpc("agent_define_core", p_id=None, p_row={**values, "slug": slug})


async def edit(db: Db, slug: str, values: dict, core: dict | None = None) -> None:
    """The owner edits any Agent; Core only the ones it created, never itself."""
    agent = await row(db, slug)
    values = await _columns(db, values)
    if core is None:
        if "permissions" in values:
            values["created_by"] = "owner"  # an Agent the owner re-grants is the owner's: Core can no longer edit it
        if values:
            await db.update("agents", values, id=agent["id"])
        return
    if agent["human_channel"] or agent["created_by"] != "core":
        raise AgentsError(f"Core edits only the Agents it created; '{_shown(slug)}' is not one.")
    _model_ok(values, core)
    if "permissions" in values:
        values["permissions"] = within(values["permissions"], core, agent["permissions"] or {})
    await db.rpc("agent_define_core", p_id=agent["id"], p_row=values)


async def _pair(db: Db, from_slug: str, to_slug: str) -> dict:
    return {"from_agent": (await row(db, from_slug))["id"], "to_agent": (await row(db, to_slug))["id"]}


async def route_set(db: Db, from_slug: str, to_slug: str) -> None:
    await db.upsert("agent_routes", await _pair(db, from_slug, to_slug))


async def route_rm(db: Db, from_slug: str, to_slug: str) -> None:
    await db.delete("agent_routes", **await _pair(db, from_slug, to_slug))
