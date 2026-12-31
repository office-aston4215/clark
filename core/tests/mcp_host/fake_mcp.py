"""A stdio MCP server for the shared-host tests: `python fake_mcp.py LOG [fail]`. LOG gets a line for each start, each
`slow` call that begins and each one that is cancelled. With `fail` it ends before the handshake."""

import asyncio
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ToolAnnotations

LOG = Path(sys.argv[1])


def note(text: str) -> None:
    with LOG.open("a") as f:
        f.write(f"{text}\n")


note("start")
if sys.argv[2:] == ["fail"]:
    sys.exit(3)

server = MCPServer("fake")


@server.tool(annotations=ToolAnnotations(read_only_hint=True), title="The process")
def pid() -> int:
    """Which process answers."""
    return os.getpid()


@server.tool()
def echo(text: str, extra: dict | None = None) -> dict:
    return {"text": text, "extra": extra, "none": None}


@server.tool()
def fails() -> str:
    raise ValueError("no such thing")


@server.tool()
def env_value(key: str) -> str:
    return os.environ.get(key, "")


@server.tool()
async def slow(seconds: float) -> str:
    note("slow")
    try:
        await asyncio.sleep(seconds)
    except asyncio.CancelledError:
        note("cancelled")
        raise
    return "done"


@server.tool()
def crash() -> str:
    os._exit(3)


@server.tool()
async def add_tool(ctx: Context) -> str:
    @server.tool()
    def extra() -> str:
        return "extra"

    await ctx.session.send_tool_list_changed()
    return "added"


if __name__ == "__main__":
    server.run("stdio")
