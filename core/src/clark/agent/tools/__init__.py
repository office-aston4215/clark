"""Clark's tools, defined once and handed to every provider.

Permissions are enforced here: an agent only receives the tools its `permissions` grant.
"""

import asyncio
import contextlib
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any

from clark.agent.approvals import gate, permission_name
from clark.agent.context import ToolContext
from clark.agent.mcp_client import McpServers
from clark.agent.tools.approval import approval_tools
from clark.agent.tools.browser import browser_tools
from clark.agent.tools.call import call_tools
from clark.agent.tools.core import core_tools
from clark.agent.tools.device import device_tools
from clark.agent.tools.file import file_tools
from clark.agent.tools.google import google_tools
from clark.agent.tools.health import health_tools
from clark.agent.tools.memory import memory_tools
from clark.agent.tools.oversight import oversight_tools
from clark.agent.tools.phone import phone_tools
from clark.agent.tools.schema import text_schema
from clark.agent.tools.trigger import trigger_tools
from clark.agent.tools.web import web_tools
from clark.common.text import printable
from clark.kernel.db import Db
from clark.kernel.google import allowed_accounts
from clark.kernel.permissions import allowed_devices, approval_required, health_allowed
from clark.kernel.proc import kill_tree
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

# output past this goes to a file, and the result holds the file's path and this much of its end
BASH_KEEP_BYTES = 1 << 18
BASH_READ_BYTES = 1 << 16
BASH_OUTPUT_DIR = ".clark-output"  # in the workspace


def _output_file(cwd: str | None) -> IO[bytes]:
    folder = Path(cwd or tempfile.gettempdir(), BASH_OUTPUT_DIR)
    folder.mkdir(exist_ok=True)
    (folder / ".gitignore").write_text("*\n", encoding="utf-8")  # a workspace may be a repository
    return tempfile.NamedTemporaryFile(dir=folder, prefix="bash-", suffix=".txt", delete=False)


async def _bash(command: str, cwd: str | None) -> ToolResult:
    """The command's exit code and output. A large output never sits in memory whole: it goes to a file as it comes."""
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    kept, file = bytearray(), None
    try:
        while chunk := await proc.stdout.read(BASH_READ_BYTES):
            kept += chunk
            if file:
                file.write(chunk)
            elif len(kept) > BASH_KEEP_BYTES:
                file = _output_file(cwd)
                file.write(kept)
            if len(kept) > 2 * BASH_KEEP_BYTES:
                del kept[:-BASH_KEEP_BYTES]
        await proc.wait()
    except BaseException:  # a cancel, or a full disk: the shell's children would outlive a plain kill
        # Synchronous: the kill happens before any await. Not guarded by returncode: asyncio holds the
        # process handle until it is reaped, so the pid is not reused, and an exited shell may have live children.
        kill_tree(proc.pid)
        if proc.returncode is None:
            with contextlib.suppress(OSError):
                proc.kill()  # fallback when taskkill failed
        await proc.wait()
        raise
    finally:
        if file:
            file.close()
    out = kept[-BASH_KEEP_BYTES:] if file else kept
    note = f"(The output is long: all of it is in {file.name}; this is its end.)\n" if file else ""
    text = f"exit code {proc.returncode}\n{note}{out.decode(errors='replace')}"
    return failure(text, "exit_code") if proc.returncode else ToolResult(text, effect_state="completed")


def tools_for(agent_row: dict, ctx: ToolContext) -> list[ToolSpec]:
    permissions = agent_row.get("permissions") or {}
    tools = [
        ToolSpec(
            "message_send",
            "Send a message to another agent (Core included) by its slug.",
            text_schema({"to": "Recipient agent slug.", "body": "Message text."}),
            lambda a: ctx.send_message(a["to"], a["body"]),
            effect=True,
        ),
        ToolSpec(
            "task_done",
            "Close the current task with its result.",
            text_schema({"result": "What was done."}),
            lambda a: ctx.task_done(a["result"]),
            effect=False,
        ),
        ToolSpec(
            "task_failed",
            "Close the current task as failed, with the reason.",
            text_schema({"reason": "Why the task failed."}),
            lambda a: ctx.task_failed(a["reason"]),
            effect=False,
        ),
        ToolSpec(
            "task_split",
            "Split off a subtask for an agent (default: yourself; another agent needs a route and must be switched "
            "on). Its result comes back to this task when it closes; end your turn without closing to wait for it.",
            text_schema(
                {"title": "Subtask title.", "body": "What the subtask must do."},
                {"agent": "Slug of the agent that does it (default: yourself)."},
            ),
            lambda a: ctx.task_split(a["title"], a["body"], a.get("agent") or ""),
            effect=True,
        ),
        ToolSpec(
            "agent_list",
            "List every agent: slug, name, group, whether you have a route to it, and whether it is enabled.",
            {"type": "object", "properties": {}},
            lambda a: ctx.agent_list(),
            effect=False,
        ),
        *trigger_tools(agent_row, ctx),
    ]
    if not agent_row.get("human_channel"):
        tools.append(
            ToolSpec(
                "tell_manager",
                "Tell your superior (Core when you have none) about this task when no request started it (an event's "
                "task, a subtask, an error report): its result reaches no one by itself. Needs no route.",
                text_schema({"body": "What your superior should know."}),
                lambda a: ctx.tell_manager(a["body"]),
                effect=True,
            )
        )
    if permissions.get("bash") is True:  # a string like "false" is truthy, and grants nothing
        # The claude_sdk and codex providers swap this spec for their own shell and file tools (D-EL).
        cwd = agent_row.get("workspace")
        tools.append(
            ToolSpec(
                "bash",
                "Run a shell command in the agent workspace; returns exit code and output.",
                text_schema({"command": "The command to run."}),
                lambda a: _bash(a["command"], cwd),
                effect=True,
            )
        )
    if allowed_accounts(agent_row):
        tools += google_tools(agent_row, key=ctx.effect_key)
    if allowed_devices(agent_row):
        tools += device_tools(agent_row, ctx) + phone_tools(agent_row, ctx)
    if health_allowed(agent_row):
        tools += health_tools(agent_row, ctx)
    tools += oversight_tools(agent_row, ctx)
    if agent_row.get("human_channel"):
        tools += call_tools(ctx) + core_tools(agent_row, ctx, unknown_approvals) + approval_tools(ctx)
    extra = (
        memory_tools(agent_row, ctx)
        + file_tools(agent_row, ctx)
        + web_tools(agent_row, ctx)
        + browser_tools(agent_row, ctx)
    )
    mcp: McpServers | None = getattr(ctx, "mcp", None)  # an executor's conversation carries the process's servers
    if mcp:
        extra += mcp.tools()
    return gate(agent_row, tools + extra, ctx)  # every spec, built-in and MCP alike, goes through


def built_in(agent_row: dict | None = None) -> dict[str, ToolSpec]:
    """The built-in tools `agent_row` holds, by the name `permissions.approval` uses; without a row, every one an Agent
    can have. Building the specs runs none."""
    everything = {
        "bash": True,
        "web": True,
        "browser": True,
        "health": True,
        "memory": "write",
        "google_accounts": ["-"],
        "devices": ["-"],
        "paths": ["-"],
        "oversee": "all",
    }
    ctx: Any = SimpleNamespace(db=None, effect_key=None)
    rows = (
        [agent_row]
        if agent_row
        else [{"id": "", "slug": "", "human_channel": core, "permissions": everything} for core in (True, False)]
    )
    return {permission_name(s): s for row in rows for s in tools_for(row, ctx)}


def tool_names() -> set[str]:
    """Every built-in tool an Agent can have, as `permissions.approval` names it."""
    return set(built_in())


async def unknown_approvals(db: Db, values: dict, *stored: dict) -> str | None:
    """Why `values` may not be written: a newly listed `permissions.approval` name that no tool has would hold back
    nothing. The app's ops and Core's tools both ask here; a name one of the `stored` rows lists may stay."""
    if not isinstance(values.get("permissions"), dict):
        return None  # nothing listed, or not permissions at all: `permissions.validate` refuses that
    new = set(approval_required(values)).difference(tool_names(), *map(approval_required, stored))
    if new:
        new -= {f"mcp.{r['name']}.{t}" for r in await db.select("mcp_servers") for t in r["tool_pins"] or {}}
    if not new:
        return None
    named = ", ".join(sorted(printable(n, newlines=False) for n in new))
    return f"No tool is named {named}. An MCP tool is mcp.<server>.<tool>, once it is accepted."
