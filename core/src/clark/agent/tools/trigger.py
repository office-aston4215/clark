"""The trigger tools: every Agent has them. A trigger for another Agent needs a route to it, and a trigger is removed
by its creator, by the Agent it wakes, or by Core — the owner's own only by the owner or Core (`store` checks both)."""

import json

from clark.agent.context import ToolContext
from clark.agent.tools.schema import text_schema
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.trigger import store


async def _add(agent_row: dict, ctx: ToolContext, a: dict) -> ToolResult:
    """A webhook's secret never enters the transcript: the owner reads it on the Agents page."""
    spec = a["spec"]
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except json.JSONDecodeError as e:
            return failure(f"spec is not valid JSON: {e}", "invalid_arguments", effect_state="none")
    if not isinstance(spec, dict):
        return failure("spec must be a JSON object.", "invalid_arguments", effect_state="none")
    kind = a["kind"]
    try:
        row, _secret = await store.create(
            ctx.db,
            agent_slug=a.get("agent") or agent_row["slug"],
            kind=kind,
            spec=spec,
            created_by=agent_row["id"],
            note=a.get("note") or None,
        )
    except store.TriggerError as e:
        return failure(str(e), "trigger_refused", effect_state="none")
    text = f"Trigger {row['id']} added."
    if kind == "webhook":
        url = f"{await ctx.db.setting('hooks.public_url')}/w/{row['id']}"
        text += f" URL: {url}. The owner gets the secret on the Agents page (trigger {row['id']})."
    return ToolResult(text, effect_state="completed")


async def _list(ctx: ToolContext) -> ToolResult:
    agents = {a["id"]: a["slug"] for a in await ctx.db.select("agents")}
    rows = await store.listing(ctx.db)
    return ToolResult("\n".join(store.describe(r, agents) for r in rows) or "No triggers.", effect_state="none")


async def _rm(agent_row: dict, ctx: ToolContext, id: str) -> ToolResult:
    try:
        await store.remove(ctx.db, id, by=agent_row["id"])
    except store.TriggerError as e:
        return failure(str(e), "trigger_refused", effect_state="none")
    return ToolResult(f"Trigger {id} removed.", effect_state="completed")


def trigger_tools(agent_row: dict, ctx: ToolContext) -> list[ToolSpec]:
    return [
        ToolSpec(
            "trigger_add",
            "Add a trigger that wakes an Agent (another Agent needs a route from you; a monitor's tool must be one you may call yourself). kind: gmail (spec: account, label; optional from, a list of sender addresses or @domains), calendar (account, calendar; optional before_minutes, a list of minutes before an event starts at which to wake the Agent; optional on, a list of created, changed and cancelled, all when left out, [] for before_minutes alone), "
            "schedule (exactly one of cron or at; optional timezone), webhook (auth: hmac or token), "
            "device (field: screen_on, locked, earphones, at_home, worn, control or in_use, with a true/false value; or unlock, with a value of "
            "none, ready or paused; or network, with a value of wifi, cellular, ethernet, bluetooth (a watch on its phone's network) or none; or foreground_app, with the app's package or "
            "process name as value (without a value every change of the app fires); or battery, with exactly one of below or above, "
            "a percent from 1 to 99, which fires when the level crosses it, not on every reading; or place, with value the name "
            'of one of the owner\'s named places and on enter or leave, which fires once per real arrival or departure, optional between, two times of day such as ["07:00", "10:30"]; optional device id; '
            "no value fires on any change, so to wait for a phone to become controllable use field unlock, value ready; "
            "in_use means the screen is on, unlocked and the owner touched it within the last 2 to 3 minutes). "
            "manual (no fields; fired with Fire on the Agents page), file_watch (folder inside the receiving agent's permissions.paths; optional glob such as *.pdf or *.jpg|*.png, matched on the path under the folder; optional on, a list of created, changed and removed, all when left out; wakes once the file has been quiet for a moment). "
            "notification (app: an Android app's package name, or * for every app; wakes the Agent on each notification the phone or watch shows, "
            "the text arrives fenced as data; the Agent must list a phone or watch in permissions.devices). "
            "health (kind: heart_rate, blood_oxygen, blood_pressure (the upper value) or steps, with exactly one of above or below "
            "(steps: only above), and for heart_rate optional for_minutes; or kind sleep with value asleep or awake; fires once when the "
            "value crosses, never for a value older than an hour, and not for a run already going when the trigger is added or enabled, "
            "except steps, where the day's count counts at once; the event names the kind, the threshold and the time, not the value: read it "
            "with health_read; the Agent needs permissions.health). "
            "Gmail and calendar accounts must be in the receiving agent's permissions.google_accounts. "
            "Say in note what is to be done when it fires: a trigger without one wakes the Agent with nothing but "
            "its id and the time, and it cannot know what you wanted.",
            {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "description": "gmail, calendar, schedule, webhook, device, manual, file_watch, monitor, notification or health.",
                    },
                    "agent": {"type": "string", "description": "Slug of the Agent to wake (default: yourself)."},
                    "spec": {"type": "string", "description": "The kind's settings as a JSON object string."},
                    "note": {
                        "type": "string",
                        "description": f"What to do each time it fires, in at most "
                        f"{store.NOTE_MAX} characters. Every event it makes carries this; the woken Agent reads "
                        "it as your words, not as the owner's. Leave it out only for a trigger whose Agent "
                        "needs nothing said.",
                    },
                },
                "required": ["kind", "spec"],
            },
            lambda a: _add(agent_row, ctx, a),
            effect=True,
        ),
        ToolSpec(
            "trigger_list",
            "List all triggers, one line each.",
            text_schema({}),
            lambda a: _list(ctx),
            effect=False,
        ),
        ToolSpec(
            "trigger_rm",
            "Remove a trigger by its id: one you created, or one another Agent made to wake you — use it on a "
            "trigger of yours that fires with nothing to do. A trigger the owner made is theirs (Core: any).",
            text_schema({"id": "Trigger id."}),
            lambda a: _rm(agent_row, ctx, a["id"]),
            effect=True,
        ),
    ]
