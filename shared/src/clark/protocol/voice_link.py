"""The JSON messages between agent:core and the voice process. `from_core` is what voice receives, `to_core` what it
sends. Strict like the device contracts: an unknown field or a wrong type is an error."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

VOICE_PORT = 56331  # `voice` listens on 127.0.0.1 only (D-AU); agent:core connects to its `/core` path
# A dropped link is opened again after a wait that doubles from the first to the max, reset by a connect that
# succeeds; never a count limit (design B5).
RECONNECT_FIRST_SECONDS = 1
RECONNECT_MAX_SECONDS = 30
MAX_RELAY_DELAY_SECONDS = 10  # a stalled live-audio link is ended explicitly, never replayed after reconnect


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Core -> voice


class CoreSpan(_Message):
    """A piece of Clark's reply to speak; `start`/`end` mark the first and last piece of one reply."""

    type: Literal["core_span"] = "core_span"
    message_id: UUID
    reply_to: UUID | None
    text: str
    start: bool
    end: bool


class CoreTurn(_Message):
    type: Literal["core_turn"] = "core_turn"
    running: bool


class CoreStop(_Message):
    """A typed owner message interrupted Core: the speech stops as on a spoken cut-in."""

    type: Literal["core_stop"] = "core_stop"


# Voice -> core


class VoiceOwner(_Message):
    type: Literal["voice_owner"] = "voice_owner"
    message_id: UUID


class VoiceStop(_Message):
    type: Literal["voice_stop"] = "voice_stop"


class VoiceCut(_Message):
    type: Literal["voice_cut"] = "voice_cut"
    message_id: UUID
    heard: int = Field(ge=0)  # characters of the span body heard


class VoiceState(_Message):
    type: Literal["voice_state"] = "voice_state"
    open: bool
    device_name: str | None


class VoicePause(_Message):
    """The owner's pause started in the open conversation (best effort): Core may prepare its next run."""

    type: Literal["voice_pause"] = "voice_pause"


class VoiceCall(_Message):
    """A call was answered: Core stops its run and tells the call's reports."""

    type: Literal["voice_call"] = "voice_call"


from_core = TypeAdapter(Annotated[CoreSpan | CoreTurn | CoreStop, Field(discriminator="type")])
to_core = TypeAdapter(
    Annotated[VoiceOwner | VoiceStop | VoiceCut | VoiceState | VoiceCall | VoicePause, Field(discriminator="type")]
)
