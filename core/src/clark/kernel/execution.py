"""Execution ownership contract shared by orchestration and model adapters."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from clark.kernel.toolspec import ToolSpec


class LeaseLost(Exception):
    """The task is held by another run now (the stall sweep took it): this run writes nothing more for it."""


@dataclass(frozen=True)
class Invocation:
    task_id: str
    spec: ToolSpec | None


_invocation: ContextVar[Invocation | None] = ContextVar("clark_tool_invocation", default=None)


def current_invocation() -> Invocation | None:
    return _invocation.get()


@contextmanager
def bind_invocation(task_id: str, spec: ToolSpec | None):
    """Explicit approved-call context, inherited by its child task but isolated from sibling turns."""
    token = _invocation.set(Invocation(task_id, spec))
    try:
        yield
    finally:
        _invocation.reset(token)
