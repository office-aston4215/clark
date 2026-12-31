"""The columns of the tables read most, for the type checker: `Db.one` and `Db.select` return these rows, so a column
that does not exist is a pyright error. Written from the schema; `tests/kernel/test_rows.py` fails when they differ.
Values are what PostgREST's JSON gives: ids and times are strings."""

from collections.abc import Mapping
from typing import Any, TypedDict

Row = Mapping[str, Any]  # a parameter that takes any table's row: a typed row is no `dict` to the checker


class TaskRow(TypedDict):
    id: str
    agent_id: str
    parent_id: str | None
    origin_message_id: str | None
    origin_event_id: str | None
    title: str
    body: str | None
    state: str
    heartbeat_at: str
    restarts: int
    result: Any  # jsonb
    created_at: str
    closed_at: str | None
    stall_reported: bool
    run_id: str | None


class MessageRow(TypedDict):
    """The view `messages`: message_content with its delivery."""

    id: str
    thread_id: str
    from_agent: str | None
    to_agent: str | None
    body: str
    label: str | None
    spoken: bool
    read_at: str | None
    created_at: str
    kind: str
    streaming: bool
    device_id: str | None
    cut: bool
    unheard: bool
    item_id: int | None
    item_offset: int | None
    priority: str | None
    ladder_state: str | None
    ladder_tries: int
    laddered_at: str | None
    ladder_result: str | None
    ladder_event: str | None
    call_id: str | None
    approval_id: str | None


class DeviceRow(TypedDict):
    id: str
    name: str
    platform: str
    fcm_token: str | None
    screen_on: bool | None
    locked: bool | None
    earphones: bool | None
    at_home: bool | None
    worn: bool | None
    state_at: str | None
    connected_at: str | None
    disconnected_at: str | None
    created_at: str
    control: bool
    unlock: str
    hardware_hash: str | None
    capabilities: list[str]
    foreground_app: str | None
    last_input_at: str | None
    network: str | None
    battery: int | None
    place: str | None
    owner_since: str | None
    owner_until: str | None


class CallRow(TypedDict):
    id: str
    created_at: str
    origin: str
    reason: str | None
    state: str
    result: str | None
    tries: int
    ring_until: str | None
    next_at: str | None
    device_id: str | None
    answered_at: str | None
    conversation_id: str | None
    end_requested_at: str | None
    ended_reason: str | None
    ended_at: str | None
    dropped: bool
