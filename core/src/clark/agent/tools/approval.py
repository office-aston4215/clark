"""Core's approval tools (D-EV): the pending approvals, and a decision on the owner's spoken answer. The model names
the approval and the answer, never the evidence: the handler binds the newest spoken owner message of the current
run, and `approval_decide_voice` checks it is the owner's, spoken, newer than the request and fresh."""

from datetime import datetime

from postgrest.exceptions import APIError

from clark.agent.context import ToolContext
from clark.common.text import fenced
from clark.kernel.audit import audit
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

NO_SPOKEN = "Not decided: no spoken answer in this turn. Ask the owner by voice; a typed answer never decides."


def approval_tools(ctx: ToolContext) -> list[ToolSpec]:
    async def approvals_pending(a: dict) -> ToolResult:
        rows = await ctx.db.select("approvals", order="created_at", state="pending")
        if not rows:
            return ToolResult("No approval is waiting.", effect_state="none")
        agents = await ctx.db.select("agents", in_={"id": [r["agent_id"] for r in rows]})
        slugs = {g["id"]: g["slug"] for g in agents}
        return ToolResult(
            "\n".join(
                f"Approval {r['id']} for {slugs.get(r['agent_id'], 'a removed agent')} ({r['created_at']}):\n"
                + fenced("the request", r["summary"])
                for r in rows
            ),
            effect_state="none",
        )

    async def approval_decide(a: dict) -> ToolResult:
        target = a["approval_id"]
        spoken = [m for m in ctx.owner_messages() if m["spoken"]]
        if not spoken:
            await audit(ctx.db, "approval.voice_refused", target, {"reason": "no_spoken_answer"})
            return failure(NO_SPOKEN, "no_spoken_answer", effect_state="none")
        evidence = max(spoken, key=lambda m: datetime.fromisoformat(m["created_at"]))
        try:
            state = await ctx.db.rpc(
                "approval_decide_voice", p_id=target, p_approve=a["approve"], p_message_id=evidence["id"]
            )
        except APIError as e:
            await audit(ctx.db, "approval.voice_refused", target, {"reason": e.message, "message": evidence["id"]})
            return failure(f"Not decided: {e.message}", "refused", effect_state="none")
        return ToolResult(f"Approval {target} {state} on the owner's spoken answer.", effect_state="completed")

    return [
        ToolSpec(
            "approvals_pending",
            "List the tool calls waiting for the owner's approval: id, Agent and the request.",
            {"type": "object", "properties": {}},
            approvals_pending,
            effect=False,
        ),
        ToolSpec(
            "approval_decide",
            "Approve or deny a pending approval on the owner's spoken answer in this turn. Call it only after the "
            "owner clearly said yes or no by voice; a typed answer is refused.",
            {
                "type": "object",
                "properties": {
                    "approval_id": {"type": "string", "description": "The approval's id."},
                    "approve": {"type": "boolean", "description": "True for the owner's yes, false for no."},
                },
                "required": ["approval_id", "approve"],
            },
            approval_decide,
            effect=True,
        ),
    ]
