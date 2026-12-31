"""Explicit state owned by one run of turns; Core's run adds the owner-message spans it streams."""

import asyncio
from dataclasses import dataclass, field
from uuid import uuid4

from clark.agent.labels import LabelSplitter
from clark.providers.base import ThinkingDelta

NO_REPLY = ("result", "error", "notice")  # a task one of these started sends no result back (D-S, D-GH)


@dataclass
class RunState:
    """One run of turns: the tasks it answers, their session, and what the turns produced."""

    tasks: list[dict]
    session: str
    origins: list[dict] = field(default_factory=list)  # the tasks' origin messages
    added_origins: set[str] = field(default_factory=set)  # ids of origin messages this run put into the transcript
    thread: str | None = None  # messages sent during the run join this thread
    closed: bool = False
    text: str = ""  # model text of the run; the result when the run closes its tasks
    buf: str = ""  # model text not yet in the transcript
    thinking: list[dict] = field(default_factory=list)  # thinking blocks not yet in the transcript, stored first
    items: list[dict] | None = None  # the current segment's items as of the last read; `_prepare` adds to it
    segment: dict | None = None  # the current segment: seq, summary, bundle (segments.py)
    fresh: bool = False  # `_prepare` just read `items`: the run's first turn takes them without a second read
    run: str = field(default_factory=lambda: str(uuid4()))  # the lease: only this run writes for its tasks
    turn: dict | None = None  # the task whose input started the current turn; calls are recorded against it
    subtask_added: bool = False  # `park` put a closed subtask's result into the transcript (Core answers it, I1)
    last_input: int = 0  # the prompt size (input + cache) of the last model call: it decides the segment's end

    def add_thinking(self, delta: ThinkingDelta) -> None:
        if not self.thinking or "signature" in self.thinking[-1]:  # a signature closed the last block
            self.thinking.append({"text": ""})
        self.thinking[-1]["text"] += delta.text
        if delta.signature:
            self.thinking[-1]["signature"] = delta.signature


@dataclass
class CoreState(RunState):
    """Core's run: the labelled spans of its text, each streamed into an owner message row."""

    labelled: bool = False
    unmarked: bool = False  # the text since the last tool call or marker has no marker: the owner does not see it
    spoke: bool = False  # a [Conversation] span was written in this run
    ladder_event: str | None = None  # the run's first task whose origin event is a report_ladder event
    splitter: LabelSplitter | None = None  # kept across a limit-interrupted turn and its continuation
    row: dict | None = None  # the owner message the current label span streams into
    unwritten: bool = False  # `row` holds text its stored row does not have yet
    written: float = 0.0  # time.monotonic() of the last write of `row`
    spans: dict[str, int] = field(default_factory=dict)  # span row id -> where its body starts in `text`
    sent: int = 0  # characters of `row`'s body already stored (its insert and the deltas after it)
    seq: int = 0  # seq of the span's last delta row
    inserting: asyncio.Future | None = None  # the insert of `row`; its start went to `voice` before it
    generation: int = 0  # the voice link's generation when the current span started


def require_run(work: RunState | None) -> RunState:
    assert work is not None, "a tool runs inside a task"
    return work


def core_state(work: RunState) -> CoreState:
    assert isinstance(work, CoreState), "Core's runs hold a CoreState"
    return work
