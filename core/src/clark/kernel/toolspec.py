"""A tool's spec: the shape every tool module and provider adapter shares."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from clark.kernel.tool_result import ToolResult


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict  # JSON Schema of the arguments object
    handler: Callable[[dict], Awaitable[ToolResult]]
    effect: bool  # True: the call has an outside effect and is logged started/finished
    approval: bool = False  # the owner must approve each call: `handler` only files the request (approvals.gate)
    permission: str | None = None  # the name `permissions.approval` lists, when it differs from `name` (an MCP tool)
    # a gated spec's own handler, run once the owner approves
    direct: Callable[[dict], Awaitable[ToolResult]] | None = None
