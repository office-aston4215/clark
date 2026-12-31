"""Core's tools over the Agents and routes it may set (D-EN). Only the `human_channel` Agent gets them; the rules live
in the kernel and in SQL."""

from collections.abc import Awaitable, Callable

from postgrest.exceptions import APIError

from clark.agent.context import ToolContext
from clark.agent.tools.oversight import refused as _refused
from clark.agent.tools.schema import text_schema
from clark.kernel import agents
from clark.kernel.keys import parse_pair
from clark.kernel.tool_result import ToolResult
from clark.kernel.toolspec import ToolSpec

AGENT_FIELDS = {
    "name": {"type": "string", "description": "Display name (default: the slug)."},
    "system_prompt": {"type": "string", "description": "The Agent's instructions."},
    "model": {"type": "string", "description": "provider/model, e.g. anthropic/claude-opus-4-5."},
    "permissions": {
        "type": "object",
        "description": "At most your own: bash, web, memory (none, read or write; "
        "absent means write), memory_sensitivity (the most sensitive memories it sees: normal, "
        "personal, sensitive or secret_ref; absent means no limit), google_accounts, devices, "
        "credentials, mcp, paths, approval, device_paths "
        "(within your own device_paths: per device id, the folders it may use there). Replaces the "
        "whole object; approval may only grow.",
    },
    "group": {"type": "string", "description": 'Group name; "" leaves the group.'},
}
SLUG = {"type": "string", "description": "The Agent's slug: lowercase letters, digits, - and _."}
ROUTE = text_schema({"from": "Slug of the Agent that may send.", "to": "Slug of the Agent it may reach."})


def core_tools(
    agent_row: dict, ctx: ToolContext, unknown_approvals: Callable[..., Awaitable[str | None]]
) -> list[ToolSpec]:
    def values(a: dict) -> dict:
        out = {k: a[k] for k in ("name", "system_prompt", "permissions", "group", "enabled") if k in a}
        if "model" in a:
            out["model"] = parse_pair(a["model"])  # exactly {"provider", "model"}: Core sets no other model keys
        return out

    async def check(new: dict, *stored: dict) -> None:
        """The app's check of approval names; Core's own may stay, since D-EN keeps them on every Agent it grants."""
        if refusal := await unknown_approvals(ctx.db, new, agent_row, *stored):
            raise agents.AgentsError(refusal)

    async def agent_add(a: dict) -> ToolResult:
        try:
            new = values(a)
            await check(new)
            row = await agents.add(ctx.db, a["slug"], new, core=agent_row)
        except (ValueError, APIError) as e:  # AgentsError, PermissionsError and parse_pair's refusals
            return _refused(e)
        return ToolResult(f"Agent {row['slug']} added (enabled: {row['enabled']}).", effect_state="completed")

    async def agent_edit(a: dict) -> ToolResult:
        try:
            new = values(a)
            await check(new, await agents.row(ctx.db, a["slug"]))
            await agents.edit(ctx.db, a["slug"], new, core=agent_row)
        except (ValueError, APIError) as e:
            return _refused(e)
        return ToolResult(f"Agent {a['slug']} updated.", effect_state="completed")

    async def route_set(a: dict) -> ToolResult:
        try:
            await agents.route_set(ctx.db, a["from"], a["to"])
        except (ValueError, APIError) as e:
            return _refused(e)
        return ToolResult(f"Route {a['from']} -> {a['to']} set.", effect_state="completed")

    async def route_rm(a: dict) -> ToolResult:
        try:
            await agents.route_rm(ctx.db, a["from"], a["to"])
        except (ValueError, APIError) as e:
            return _refused(e)
        return ToolResult(f"Route {a['from']} -> {a['to']} removed.", effect_state="completed")

    return [
        ToolSpec(
            "agent_add",
            "Create an Agent with rights no greater than yours; it starts once the supervisor sees it.",
            {"type": "object", "properties": {"slug": SLUG, **AGENT_FIELDS}, "required": ["slug"]},
            agent_add,
            effect=True,
        ),
        ToolSpec(
            "agent_edit",
            "Change an Agent you created: name, instructions, model, permissions, group, or enabled.",
            {
                "type": "object",
                "properties": {
                    "slug": SLUG,
                    **AGENT_FIELDS,
                    "enabled": {"type": "boolean", "description": "false stops it, true starts it."},
                },
                "required": ["slug"],
            },
            agent_edit,
            effect=True,
        ),
        ToolSpec(
            "route_set",
            "Let one Agent message or split work to another (any two Agents).",
            ROUTE,
            route_set,
            effect=True,
        ),
        ToolSpec("route_rm", "Remove a route between two Agents.", ROUTE, route_rm, effect=True),
    ]
