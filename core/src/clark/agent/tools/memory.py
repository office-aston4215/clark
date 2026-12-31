"""An Agent's memory tools (D-CD, D-CE): the tools of `clark.memory.server.tools`, called through the memory process's
loopback port as `agent:<slug>`, so no Agent loads a model. Which ones follows `permissions.memory`: none, read (the
read tools), write (all but memory_confirm; the default). Core with write also gets memory_confirm, whose evidence its
handler binds (D-ER). Results reach the model fenced (D-AG); a refusal or an unreachable memory process is plain
text."""

import json

from clark.agent.context import ToolContext
from clark.common.text import fenced
from clark.kernel import permissions
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.memory.server import loopback
from clark.memory.server.contracts import CORE_CONFIRM_SCHEMA, NO_OWNER_MESSAGE, TOOLS

SOURCED = ("memory_write", "relation_add")  # the task they are called in tells where the memory came from (D-GC)


async def loopback_call(caller: str, tool: str, args: dict, task: str | None = None) -> ToolResult:
    """The tool's result fenced, or the refusal as text."""
    body = await loopback.call(caller, tool, args, task)
    if "error" in body:
        return failure(body["error"], "memory_error")
    return ToolResult(fenced("memory", json.dumps(body["result"], ensure_ascii=False)))


def memory_tools(agent_row: dict, ctx: ToolContext) -> list[ToolSpec]:
    level = permissions.memory_level(agent_row)  # the same reading as the memory loopback
    if level is None:
        return []
    caller = f"agent:{agent_row.get('slug')}"

    def handler(name: str):
        return lambda args: loopback_call(caller, name, args, ctx.task_id() if name in SOURCED else None)

    async def confirm(args: dict) -> ToolResult:
        """The evidence is the owner's newest message this run added to the transcript, chosen here, never by the
        model (D-ER); an old parent task's origin does not count, and outside a run there is none."""
        said = ctx.owner_messages(new=True)
        if not said:
            return failure(NO_OWNER_MESSAGE, "no_owner_message", effect_state="none")
        return await loopback_call(caller, "memory_confirm", {"id": args["id"], "message_id": said[-1]["id"]})

    specs = [
        ToolSpec(name, description, schema, handler(name), effect=right != "read")
        for name, (description, schema, right) in TOOLS.items()
        if right != "confirm" and (level == "write" or right == "read")
    ]
    if level == "write" and agent_row.get("human_channel"):
        specs.append(ToolSpec("memory_confirm", TOOLS["memory_confirm"][0], CORE_CONFIRM_SCHEMA, confirm, effect=True))
    return specs
