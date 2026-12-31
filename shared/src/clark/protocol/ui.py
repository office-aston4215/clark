"""The messages between `ui-api` and the UI apps (one WebSocket per app, path /ui; docs/architecture.md).
Both ends check every message against these models: an unknown field or a wrong type breaks the contract. `export(dir)`
writes one sample per message to contracts/ui/, which the Kotlin tests read; shared/tests/test_ui_contract.py fails
when the committed files differ from the models."""

import json
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from clark.protocol.contracts import EXPIRED, OUTDATED, REFUSED  # noqa: F401 - the same close codes as device-link


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid")


UI_PROTOCOL = "1.0.0"  # a release: raised when a change breaks apps already installed (D-HR)
PORT = 56337  # ui-api's one listener on 127.0.0.1; a tunnel route publishes its /ui path
HELLO_SECONDS = 10  # security bound on unauthenticated sockets: the hello must come within this
BROKEN = 4400  # close code for a message that breaks the contract

ErrorCode = Literal["invalid", "not_found", "refused", "failed"]

# App -> ui-api


class Hello(_Message):
    """The first message of a connection."""

    type: Literal["hello"] = "hello"
    token: str = Field(repr=False)  # tokens never appear in a logged model
    device_id: UUID  # the device row this app belongs to
    protocol: str  # the app's UI_PROTOCOL; a mismatch is closed with OUTDATED


class Auth(_Message):
    """A refreshed access token, sent before the current one expires."""

    type: Literal["auth"] = "auth"
    token: str = Field(repr=False)


class Call(_Message):
    """One op, answered by one `result` with the same request id."""

    type: Literal["call"] = "call"
    request: UUID
    op: str
    args: dict[str, Any]


class Watch(_Message):
    """Follow one view: a `view` with the same request id now and each time ui-api reads it again."""

    type: Literal["watch"] = "watch"
    request: UUID
    view: str
    args: dict[str, Any]


class Unwatch(_Message):
    """Stop following the view opened by `request`."""

    type: Literal["unwatch"] = "unwatch"
    request: UUID


class Patches(_Message):
    """This app takes `patch`: every watch after it is sent as one whole `view` (the feed too, as its items, state and
    whether they are all there are) and then patches. Sent only to a ui-api whose `welcome` offers it."""

    type: Literal["patches"] = "patches"


AppMessage = Annotated[Hello | Auth | Call | Watch | Unwatch | Patches, Field(discriminator="type")]

# ui-api -> app


class Welcome(_Message):
    """The answer to an accepted hello."""

    type: Literal["welcome"] = "welcome"
    seal_key: str  # the Main Computer's X25519 public key, base64: secrets are sealed to it
    patches: bool = True  # it knows the message `patches`; a ui-api that does not say so would close on it


class Outcome(_Message):
    """The answer to one `call`: `data` when ok, else `code` and `message`."""

    type: Literal["result"] = "result"
    request: UUID
    ok: bool
    data: dict[str, Any] | None = None
    code: ErrorCode | None = None
    message: str | None = None


class View(_Message):
    """The whole snapshot of a watched view, sent again each time ui-api reads it (a change, or the view's interval)."""

    type: Literal["view"] = "view"
    request: UUID
    data: dict[str, Any]
    # the view could not be read now (data is empty; what was sent before is old): `code: what happened`
    error: str | None = None


class Feed(_Message):
    """The feed's increment: the items whose data changed since the last `feed` of this watch (all of
    them in the first), merged by `id`; `state` only when it changed; `removed`: ids that are gone."""

    type: Literal["feed"] = "feed"
    request: UUID
    items: list[dict[str, Any]]
    state: dict[str, Any] | None = None
    removed: list[str] = []
    error: str | None = None  # as `View.error`; no items or state then


class Patch(_Message):
    """What changed in a view since the last `view` or `patch` of this watch (`protocol.patch`); it ends an error as a
    `view` does. `after`: how many of them came before it, without those that carry an error; an app that counted
    another number, or whose data the edits do not fit, watches anew."""

    type: Literal["patch"] = "patch"
    request: UUID
    after: int
    edits: list[dict[str, Any]]


class Bye(_Message):
    """Sent just before ui-api closes the socket."""

    type: Literal["bye"] = "bye"
    reason: str


ApiMessage = Annotated[Welcome | Outcome | View | Feed | Patch | Bye, Field(discriminator="type")]

app_message: TypeAdapter = TypeAdapter(AppMessage)
api_message: TypeAdapter = TypeAdapter(ApiMessage)

SAMPLE_ID = UUID("00000000-0000-4000-8000-000000000001")
SAMPLES: list[AppMessage | ApiMessage] = [
    Hello(token="not a secret", device_id=SAMPLE_ID, protocol=UI_PROTOCOL),
    Auth(token="not a secret"),
    Call(request=SAMPLE_ID, op="status", args={}),
    Watch(request=SAMPLE_ID, view="status", args={}),
    Unwatch(request=SAMPLE_ID),
    Patches(),
    Welcome(seal_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="),
    Outcome(request=SAMPLE_ID, ok=False, code="invalid", message="unknown op nope"),
    View(request=SAMPLE_ID, data={"emergency_stop": False, "processes": [{"name": "system", "at": None}]}),
    Feed(
        request=SAMPLE_ID,
        items=[{"kind": "message", "id": "m1", "body": "hello"}],
        state={
            "emergency_stop": False,  # a talk open now; the chat's timer counts from `since`
            "conversation": {"id": "c1", "device": "Main PC", "since": "2026-12-21T09:00:00+00:00"},
        },
    ),
    Patch(request=SAMPLE_ID, after=1, edits=[{"path": ["processes", 0, "at"], "set": "2026-12-21T09:00:00+00:00"}]),
    Bye(reason="expired"),
]


def files() -> dict[str, str]:
    """Relative path -> text, as `export` writes them."""
    from clark.protocol import patch, seal

    out = {f"samples/{sample.type}.json": sample.model_dump_json(indent=2) + "\n" for sample in SAMPLES}
    out["seal.json"] = json.dumps(seal.vectors(), indent=2, ensure_ascii=False) + "\n"
    out["patch.json"] = json.dumps(patch.vectors(), ensure_ascii=False) + "\n"
    return out


def export(dir: Path) -> None:
    for name, text in files().items():
        path = Path(dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
