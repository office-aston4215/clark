"""Checks for the raw settings no other command edits, used by `settings.set` (D-EQ, D-FP). Sanity bounds, not
policy (D-Z): positive counts and times, a clock time, a real IANA zone, a known model provider. The defaults live
only in the migrations' seed rows."""

from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    TypeAdapter,
    model_validator,
)

from clark.kernel.keys import MODEL_PROVIDERS


def _clock(text: str) -> str:
    datetime.strptime(text, "%H:%M")  # the parse `system.periodic.next_backup` makes; ValueError otherwise
    return text


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (
        ZoneInfoNotFoundError,
        ValueError,
        OSError,
    ):  # ZoneInfoNotFoundError is a KeyError: pydantic wants ValueError
        raise ValueError("not an IANA time zone like Asia/Seoul") from None
    return name


def _public_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or url.endswith("/"):
        raise ValueError("not an http(s) URL without a trailing slash, like https://example.com/hooks")
    return url


def _provider(name: str) -> str:
    if name not in MODEL_PROVIDERS:
        raise ValueError(f"not a model provider ({', '.join(MODEL_PROVIDERS)})")
    return name


Text = Annotated[str, Field(min_length=1)]
Seconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Bundle(_Strict):  # memory_bundle's limits (D-DD)
    days: PositiveInt
    facts: NonNegativeInt
    entities: NonNegativeInt
    episodes: NonNegativeInt
    contradictions: NonNegativeInt


class _Pair(_Strict):
    """`memory.model`: the same object as an Agent's `model`, read as such by the memory worker and setup.
    `base_url` and `credential` go together, openai only."""

    provider: Annotated[str, AfterValidator(_provider)]
    model: Text
    base_url: Text | None = None
    credential: Text | None = None

    @model_validator(mode="after")
    def _server(self):
        if (self.base_url is None) != (self.credential is None) or (self.base_url and self.provider != "openai"):
            raise ValueError("base_url and credential go together, and only with provider openai")
        return self


class _Calendar(_Strict):  # one entry of `notify.busy_calendars` (kernel.voice_gate.busy)
    account: Text
    calendar: Text


class _Quiet(_Strict):
    """`notify.quiet_hours`: two clock times in the owner's time zone; `to` before `from` is the next morning."""

    from_: Annotated[str, AfterValidator(_clock), Field(alias="from")]
    to: Annotated[str, AfterValidator(_clock)]

    @model_validator(mode="after")
    def _some_time(self):
        if self.from_ == self.to:
            raise ValueError("quiet hours need two different times")
        return self


SPEC: dict[str, TypeAdapter] = {
    "tasks.stall_seconds": TypeAdapter(PositiveInt),  # SQL casts it ::int
    "tasks.report_after_restarts": TypeAdapter(PositiveInt),
    "agents.loop_report_after": TypeAdapter(PositiveInt),
    "backup.at": TypeAdapter(Annotated[str, AfterValidator(_clock)]),
    "backup.keep": TypeAdapter(PositiveInt),
    "memory.bundle": TypeAdapter(_Bundle),
    "memory.model": TypeAdapter(_Pair | None),  # null: Core's model
    "mem.rate_per_minute": TypeAdapter(PositiveInt),
    "notify.ladder_seconds": TypeAdapter(PositiveInt),
    "notify.busy_calendars": TypeAdapter(list[_Calendar]),
    "notify.quiet_hours": TypeAdapter(_Quiet | None),  # null: none
    "home.setup_hidden": TypeAdapter(bool),  # Home's "Set up Clark" list, hidden on every device
    "call.ring_seconds": TypeAdapter(Seconds),
    "call.retry_seconds": TypeAdapter(Seconds),
    "call.silence_seconds": TypeAdapter(Seconds),
    "call.connect_seconds": TypeAdapter(Seconds),
    "web.search_model": TypeAdapter(Text),  # a Gemini model name
    "schedules.default_timezone": TypeAdapter(Annotated[str, AfterValidator(_zone)]),
    "mcp.shared": TypeAdapter(list[Text]),  # names of stdio MCP servers (kernel.shared_mcp)
    "hooks.public_url": TypeAdapter(Annotated[str, AfterValidator(_public_url)]),
}
