"""A small stdio MCP server for the connector tests: `python echo_mcp.py [hang]`.

echo(text) -> text; ping() is read-only; add_tool() adds a tool and sends tools/list_changed;
crash() ends the process in the middle of the call; leave() ends it after its answer; value(path) answers a file's text;
env_value(key) answers an environment variable; wait() never answers. With `hang` the process starts and never answers
the handshake."""

import asyncio
import os
import sys
import time
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ToolAnnotations

if sys.argv[1:] == ["hang"]:
    time.sleep(3600)

server = MCPServer("echo")


@server.tool()
def echo(text: str) -> str:
    return f"echo: {text}"


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def ping() -> str:
    return "pong"


@server.tool()
async def add_tool(ctx: Context) -> str:
    @server.tool()
    def extra() -> str:
        return "extra"

    await ctx.session.send_tool_list_changed()
    return "added"


@server.tool()
def value(path: str) -> str:
    return Path(path).read_text()


@server.tool()
async def wait() -> str:
    await asyncio.sleep(3600)
    return "never"


@server.tool()
def crash() -> str:
    os._exit(3)


@server.tool()
async def leave() -> str:
    asyncio.get_running_loop().call_later(0.2, os._exit, 3)
    return "bye"


@server.tool()
def env_value(key: str) -> str:
    return os.environ.get(key, "")


if __name__ == "__main__":
    server.run("stdio")
