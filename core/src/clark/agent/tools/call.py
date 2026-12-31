"""Core's call tools: `call_start` rings the owner's Clark apps, `call_end` hangs up or cancels the ring. The rules
(one live call, emergency stop, open conversation) live in the SQL functions; this module only words their answers."""

from postgrest.exceptions import APIError

from clark.agent.context import ToolContext
from clark.agent.tools.schema import text_schema
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

REFUSED = {
    "call_live": "A call is already live.",
    "emergency_stop": "The emergency stop is on: no calls.",
    "conversation_open": "A conversation is open: speak in the open conversation instead.",
}
LIVE = ["ringing", "waiting", "connected"]


def call_tools(ctx: ToolContext) -> list[ToolSpec]:
    async def call_start(a: dict) -> ToolResult:
        try:
            call = await ctx.db.rpc("call_start", p_reason=a["reason"])
        except APIError as e:
            if e.message in REFUSED:
                return failure(REFUSED[e.message], e.message, effect_state="none")
            raise
        return ToolResult(
            f"Calling the owner (call {call}). When they answer you get a call_answered event; if they "
            "decline, a call_declined event.",
            effect_state="completed",
        )

    async def call_end(a: dict) -> ToolResult:
        live = [c["id"] for c in await ctx.db.select("calls", in_={"state": LIVE})]
        wanted = a.get("call_id")
        if wanted is None and not live:
            return failure("No call is live.", "not_found", effect_state="none")
        if wanted is None:
            wanted = live[0]
        elif wanted not in live:
            return failure("That call already ended.", "not_found", effect_state="none")
        result = await ctx.db.rpc("call_end_request", p_call=wanted)
        if text := {"cancelled": "Cancelled the ringing call.", "ending": "Ending after your sentence."}.get(result):
            return ToolResult(text, effect_state="completed")
        return failure("That call already ended.", "not_found", effect_state="none")

    return [
        ToolSpec(
            "call_start",
            "Ring the owner's Clark apps like a phone call. Only for something of your own to say; reports call by "
            "themselves. You get a call_answered event when they answer, a call_declined event if they decline.",
            text_schema({"reason": "Why you are calling."}),
            call_start,
            effect=True,
        ),
        ToolSpec(
            "call_end",
            "End the live call (it ends after your current sentence), or cancel it while it rings.",
            text_schema({}, {"call_id": "The call's id; default the live call."}),
            call_end,
            effect=True,
        ),
    ]
