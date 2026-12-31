"""The lines Clark adds to an Agent's system prompt about its group and its place in the tree (D-GH)."""

from clark.agent.run.reports import agent_name
from clark.kernel.db import Db
from clark.providers.base import together

GROUP_NOTE = "You are in group {name}: {duty}. Its manager is {manager}."
PLACE_NOTE = "You answer to {superior}."
LEAD_NOTE = "You lead {children}."


async def group_note(db: Db, agent_row: dict) -> str:
    async def group() -> str:
        group_id = agent_row.get("group_id")
        if not (group_id and (groups := await db.select("agent_groups", id=group_id))):
            return ""
        g = groups[0]
        manager = await agent_name(db, g["manager_agent_id"]) if g["manager_agent_id"] else "none"
        return GROUP_NOTE.format(name=g["name"], duty=g["duty"], manager=manager)

    async def place() -> str:
        if not agent_row.get("parent_id"):  # one without a parent keeps the prompt it had
            return ""
        return PLACE_NOTE.format(superior=await agent_name(db, await db.superior(agent_row["id"])))

    async def lead() -> str:
        children = await db.select("agents", order="slug", parent_id=agent_row["id"], enabled=True)
        return LEAD_NOTE.format(children=", ".join(c["slug"] for c in children)) if children else ""

    return " ".join(filter(None, await together(group(), place(), lead())))
