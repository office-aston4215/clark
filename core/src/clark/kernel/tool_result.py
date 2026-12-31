"""A tool call's result: the text the model reads and the outcome the ledger records.

Every tool handler returns one; `failure` builds the result of a call that did not do what it was asked. The
model sees `text` alone; `details()` is what the ledger and the approval row store.
"""

from dataclasses import asdict, dataclass
from typing import Literal

EffectState = Literal["none", "completed", "unknown"]


@dataclass(frozen=True)
class ToolResult:
    text: str
    ok: bool = True
    code: str | None = None
    retryable: bool = False
    effect_state: EffectState = "unknown"

    def details(self) -> dict:
        details = asdict(self)
        details["output"] = details.pop("text")
        return details


def failure(text: str, code: str, *, retryable: bool = False, effect_state: EffectState = "unknown") -> ToolResult:
    return ToolResult(text, ok=False, code=code, retryable=retryable, effect_state=effect_state)
