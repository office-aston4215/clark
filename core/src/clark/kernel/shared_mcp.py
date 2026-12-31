"""Which stdio MCP servers the owner shares: `mcp-host` (`clark.mcp_host`) runs each of them once for all Agents.
Without one (the installed state) that process does not run and every Agent starts its own copies."""

PORT = 56334  # `mcp-host`'s, on 127.0.0.1 only; never published through the tunnel (D-CS)
# The names of the shared servers, a JSON list; no such row reads as none. Only the owner can know that a server keeps
# nothing of one caller for the next: sharing one that does would mix the Agents.
SETTING = "mcp.shared"


async def names(db) -> list[str]:
    rows = await db.select("settings", key=SETTING)
    value = rows[0].get("value") if rows else None
    return value if isinstance(value, list) else []  # never a text, in which any part of a name would be found
