"""The messages between `device-link` and the device apps (one WebSocket per device). Both ends check every message
against these models: an unknown field or a wrong type breaks the contract. `export(dir)` writes one sample per
message to contracts/device/, which the Kotlin tests read; shared/tests/test_contracts.py fails when the committed
files differ from the models."""

import struct
from pathlib import Path
from typing import Annotated, Any, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, model_validator


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid")


PROTOCOL = "1.0.0"  # a release: raised when a change breaks apps already installed (D-HR)
OUTDATED = 4426  # close code for a hello whose protocol is not PROTOCOL
EXPIRED = 4001  # close code for a token that expired without `auth`
REFUSED = 4003  # close code for a refused hello (a reason in SIGNED_OUT ends the session)
FRAME_MS = 20  # one audio frame on the device link, both ways


def outdated_reason(theirs: object, ours: str) -> str:
    """Why a hello of another protocol is closed. An app from before 0.9.0 counts in whole numbers and would read
    ours as an older one: it gets no number, which it takes as its own update."""
    return f"update the app (protocol {ours})" if isinstance(theirs, str) else "update the app"


# Device -> link


HANDHELD = ("android", "wear")  # what the owner carries: pushes, notifications and location come from these

Capability = Literal["voice", "control", "notifications", "location", "files", "health"]


class Hello(_Message):
    """The first message of a connection."""

    type: Literal["hello"] = "hello"
    token: str = Field(repr=False)  # tokens never appear in a logged model
    device_id: UUID  # chosen by the device once, kept for its life
    name: str
    platform: Literal["android", "windows", "wear"]
    protocol: str  # the app's PROTOCOL; a mismatch is closed with OUTDATED
    hardware_id: str | None = Field(default=None, repr=False)  # the machine's own id; only its hash is stored
    capabilities: list[Capability] = []  # what the device offers; none listed counts as all
    queue: UUID  # the outbox's id: a new one restarts the numbering of the queued messages


class Auth(_Message):
    """A refreshed access token, sent before the current one expires."""

    type: Literal["auth"] = "auth"
    token: str = Field(repr=False)


Unlock = Literal["none", "ready", "paused"]
UNLOCK_VALUES = get_args(Unlock)


class State(_Message):
    """Only the fields that changed; an absent or null field is unchanged."""

    type: Literal["state"] = "state"
    screen_on: bool | None = None
    locked: bool | None = None
    earphones: bool | None = None
    at_home: bool | None = None
    control: bool | None = None  # the owner's switch for Computer Use / Phone Use on this device
    unlock: Unlock | None = None  # whether the phone can unlock itself for Clark
    foreground_app: str | None = None  # the app in front; a trigger field (device-link shows only a plain name)
    last_input_at: AwareDatetime | None = None
    network: Literal["wifi", "cellular", "ethernet", "bluetooth", "none"] | None = None  # bluetooth: a watch's phone
    battery: int | None = Field(default=None, ge=0, le=100)
    place: str | None = None  # the named place the device is in now; "" = in none (None = unchanged)
    worn: bool | None = None  # a watch: on the owner's wrist


class Fcm(_Message):
    type: Literal["fcm"] = "fcm"
    token: str = Field(repr=False)


class _Queued(_Message):
    """A message that must arrive once and in order: numbered from 1 in the device's outbox, kept there until the link
    answers `Ack`, and sent again after a reconnect. The link handles a number only once."""

    seq: int = Field(ge=1)


class ReadCritical(_Queued):
    type: Literal["read_critical"] = "read_critical"
    id: UUID


class EmergencyStop(_Queued):
    """The owner set (`set`) or cleared the emergency stop at `at`; the link applies it only when it is newer than the
    stop's last change."""

    type: Literal["emergency_stop"] = "emergency_stop"
    set: bool
    at: AwareDatetime


class ApprovalDecide(_Queued):
    type: Literal["approval_decide"] = "approval_decide"
    id: UUID
    approve: bool


class PhoneNotification(_Queued):
    type: Literal["phone_notification"] = "phone_notification"
    key: str
    package: str
    app: str
    title: str
    text: str
    posted_at: AwareDatetime
    can_reply: bool


class NotificationsShown(_Queued):
    """The keys of every notification the device shows now, sent when its listener connects and when one it sent is
    gone: a stored one that is not among them is gone from the device."""

    type: Literal["notifications_shown"] = "notifications_shown"
    keys: list[str]


class NotificationResult(_Queued):
    type: Literal["notification_result"] = "notification_result"
    request: UUID
    ok: bool
    detail: str | None


class Location(_Queued):
    type: Literal["location"] = "location"
    request: UUID
    lat: float | None
    lon: float | None
    accuracy_m: float | None
    at: AwareDatetime | None
    error: str | None


class FileResult(_Queued):
    """The answer to `FileRequest`: `data` is the operation's result (the same keys on every device) or, when not `ok`,
    `{"error": text}` with `code` naming why. device-link hands it to the asker and never stores `data`."""

    type: Literal["file_result"] = "file_result"
    request: UUID
    ok: bool
    data: dict[str, Any] | None
    code: str | None


HealthKind = Literal["heart_rate", "blood_oxygen", "blood_pressure", "steps", "sleep", "asleep"]
_Number = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]


class HealthSample(_Message):
    """One value. Heart rate: a 5-minute bucket (`value` the average, `low`, `high`). Blood pressure: `value` over
    `low`. Steps: the day's count so far. Sleep: minutes. `asleep`: 1 or 0 from `start` on. `id` names it on its device:
    the same id again replaces it."""

    kind: HealthKind
    start: AwareDatetime
    end: AwareDatetime  # when it was last measured
    value: _Number
    low: _Number | None = None
    high: _Number | None = None
    id: str = Field(max_length=200)


class Health(_Queued):
    type: Literal["health"] = "health"
    samples: list[HealthSample] = Field(max_length=500)
    removed: list[Annotated[str, Field(max_length=200)]] = Field(max_length=500)  # ids deleted on the device


class HealthResult(_Queued):
    type: Literal["health_result"] = "health_result"
    request: UUID
    bpm: _Number | None
    at: AwareDatetime | None
    error: str | None


QUEUED = (
    ReadCritical
    | EmergencyStop
    | ApprovalDecide
    | PhoneNotification
    | NotificationsShown
    | NotificationResult
    | Location
    | FileResult
    | Health
    | HealthResult
)


# Link -> device


class Welcome(_Message):
    type: Literal["welcome"] = "welcome"
    device_id: UUID


class Reports(_Message):
    count: int
    high: int  # of `count`, the reports with priority high
    through: AwareDatetime | None


class Critical(_Message):
    id: UUID
    body: str
    created_at: AwareDatetime


class Home(_Message):
    lat: float
    lon: float
    radius_m: float


class Place(_Message):
    """A named place of the owner's (setting `notify.places`)."""

    name: str
    lat: float
    lon: float
    radius_m: float
    speak: bool = False  # Clark may say reports aloud here


class ApprovalItem(_Message):
    id: UUID
    agent: str  # the Agent's slug
    summary: str
    created_at: AwareDatetime


class Call(_Message):
    """The live call (the `calls` row): devices ring on `ringing`; `device_id` is the device that answered."""

    id: UUID
    state: Literal["ringing", "waiting", "connected"]
    ring_until: AwareDatetime
    device_id: UUID | None


class NotifyState(_Message):
    """The `notify_state.state` row, written by the notifier."""

    version: int
    reports: Reports
    critical: list[Critical]
    stop: bool  # the emergency stop is on
    approvals: list[ApprovalItem]  # pending, oldest first
    core_down: bool  # Core's process gives no sign of life
    home: Home | None
    places: list[Place] = []
    call: Call | None = None  # the one live call, if any


class Notify(_Message):
    type: Literal["notify"] = "notify"
    state: NotifyState


class Bye(_Message):
    """Sent before the link closes the connection; `reason` is a short English word or sentence, the same as the close
    reason. A 4003 close whose reason is in SIGNED_OUT ends the device's session: the same identity cannot succeed by
    retrying, so the app forgets its session and waits for a new sign-in."""

    type: Literal["bye"] = "bye"
    reason: str


class Ack(_Message):
    """Every queued message up to `seq` was handled (or was handled before): the device drops them from its outbox."""

    type: Literal["ack"] = "ack"
    seq: int


class LocationRequest(_Message):
    type: Literal["location_request"] = "location_request"
    request: UUID


class NotificationReply(_Message):
    type: Literal["notification_reply"] = "notification_reply"
    request: UUID
    key: str
    text: str


class NotificationDismiss(_Message):
    type: Literal["notification_dismiss"] = "notification_dismiss"
    request: UUID
    key: str


FileOp = Literal["read", "write", "list", "search", "copy", "move", "mkdir", "delete"]


class FileRequest(_Message):
    """One file operation on the device, confined to `roots` (the Agent's `permissions.device_paths` for it)."""

    type: Literal["file_request"] = "file_request"
    request: UUID
    op: FileOp
    args: dict[str, Any]
    roots: list[str]


class HealthMeasure(_Message):
    """Measure the heart rate now (a worn watch)."""

    type: Literal["health_measure"] = "health_measure"
    request: UUID


ASKS = LocationRequest | NotificationReply | NotificationDismiss | FileRequest | HealthMeasure

# Device -> voice (the link relays them: `voice_types`)


class Utterance(_Message):
    """The owner's recognized words; `marks` are device-measured ms from speech end (`final`)."""

    type: Literal["utterance"] = "utterance"
    conversation_id: UUID
    text: str
    provider: str
    marks: dict[str, int]


class CutIn(_Message):
    """The speaker/earphone rule fired on a recognized word."""

    type: Literal["cut_in"] = "cut_in"
    conversation_id: UUID


class SpeechStarted(_Message):
    """The device's VAD heard speech begin (every onset, whether Clark speaks or not): the owner is speaking."""

    type: Literal["speech_started"] = "speech_started"
    conversation_id: UUID


class SpeechEnded(_Message):
    """LOCAL_PAUSE_MS of silence after an onset: the owner stopped speaking (an `Utterance` may still follow)."""

    type: Literal["speech_ended"] = "speech_ended"
    conversation_id: UUID


class Heard(_Message):
    """`chars` None = the whole sentence was heard. `tts`: the provider of the entry that played it (`local` for
    Supertonic), recorded with the turn's first sound. `settled`: the sentence's last report, sent when it finished
    or was dropped."""

    type: Literal["heard"] = "heard"
    message_id: UUID
    seq: int
    chars: int | None
    first_sound_ms: int | None
    tts: str | None = None
    settled: bool = False


class TtsUsing(_Message):
    """The position in `TalkStart.tts` of the entry the device speaks with now; sent whenever it changes."""

    type: Literal["tts_using"] = "tts_using"
    conversation_id: UUID
    index: int


class About(_Message):
    """What a talk is about: Clark speaks first, about it."""

    kind: Literal["critical", "call"]
    id: UUID


class TalkWanted(_Message):
    """The owner asked for a conversation on the device itself (Android: the assist gesture, the side key), or answered
    an alarm or a missed call with one (`about`)."""

    type: Literal["talk_wanted"] = "talk_wanted"
    about: About | None = None


class TalkEnded(_Message):
    type: Literal["talk_ended"] = "talk_ended"
    conversation_id: UUID
    reason: Literal["mic", "error", "owner"]  # owner: the End button on the device


class TokensWanted(_Message):
    """Entry positions of `TalkStart`'s lists."""

    type: Literal["tokens_wanted"] = "tokens_wanted"
    stt: list[int]
    tts: list[int]


class ProviderFailed(_Message):
    """A cloud entry failed on the device (refused, quota, connection) and was skipped for the next; sent once per run
    of the same failure. `index`: its position in `TalkStart`'s list; `why`: the error kind, never the provider's
    text."""

    type: Literal["provider_failed"] = "provider_failed"
    kind: Literal["stt", "tts"]
    index: int
    why: str


# Voice -> device


class ProviderEntry(_Message):
    """The device's copy of a voice entry; keys stay on the Main Computer."""

    provider: Literal["elevenlabs", "azure", "local", "system"]
    model: str | None = None
    voice: str | None = None


class EntryToken(_Message):
    token: str = Field(repr=False)
    expires_at: AwareDatetime
    region: str | None = None  # Azure only: the region of the key that minted the token


class TalkStart(_Message):
    type: Literal["talk_start"] = "talk_start"
    conversation_id: UUID
    stt: list[ProviderEntry]
    tts: list[ProviderEntry]
    call_id: UUID | None = None  # the conversation is this call: the device shows Hang up (Android: the Telecom call)


class TalkMoved(_Message):
    """To the watch that asked for a talk (or answered a call): it is heard on `device_name`, which has the earphones.
    A `TalkEnd` with this id ends it here too; the watch may end it with `TalkEnded`."""

    type: Literal["talk_moved"] = "talk_moved"
    conversation_id: UUID
    device_name: str
    call_id: UUID | None = None


class CallAnswer(_Message):
    """The owner answered the ring; `at` is the tap time, so a late link still counts within call.connect_seconds."""

    type: Literal["call_answer"] = "call_answer"
    call_id: UUID
    at: AwareDatetime


class CallDecline(_Message):
    type: Literal["call_decline"] = "call_decline"
    call_id: UUID


class CallHangup(_Message):
    type: Literal["call_hangup"] = "call_hangup"
    call_id: UUID


class TalkEnd(_Message):
    type: Literal["talk_end"] = "talk_end"
    conversation_id: UUID


class Positions(_Message):
    """Entry positions of `TalkStart`'s lists."""

    stt: list[int]
    tts: list[int]


class Tokens(_Message):
    """One per entry of `TalkStart`'s lists, by position; None for `local` or an entry whose key is missing.
    `answers`: the positions of the `TokensWanted` this answers (only those count, a None there meaning none could be
    made); None: a full round, which replaces every position."""

    type: Literal["tokens"] = "tokens"
    stt: list[EntryToken | None]
    tts: list[EntryToken | None]
    answers: Positions | None = None


class Say(_Message):
    """Cloud TTS: the device speaks `text`."""

    type: Literal["say"] = "say"
    seq: int
    message_id: UUID
    text: str


class SayLocal(_Message):
    """Announces the downstream audio frames of `seq`."""

    type: Literal["say_local"] = "say_local"
    seq: int
    message_id: UUID
    text: str  # the sentence, for the screen
    sample_rate: int


class Stop(_Message):
    """Stop playback now; Core is being stopped. Not `EmergencyStop`, which the owner sends."""

    type: Literal["stop"] = "stop"


# Computer Use and Phone Use: the controller drives a device through these.


NodeState = Literal["disabled", "checked", "selected", "expanded", "focused", "password", "offscreen"]


class Node(_Message):
    """One element of the screen's accessibility tree. `rid`: UIA AutomationId or Android view id."""

    i: int
    parent: int | None
    role: str
    name: str
    value: str | None
    states: list[NodeState]
    rect: tuple[int, int, int, int]
    rid: str | None
    actions: list[str]
    monitor: int | None = None  # the monitor a Windows window is on

    @model_validator(mode="after")
    def _password_has_no_value(self):
        if "password" in self.states and self.value is not None:
            raise ValueError("a password node has no value")
        return self


class Expect(_Message):
    role: str
    name: str


class Typed(_Message):
    """Text the device types for Clark without it passing through a model: `value` is a secret, `apps` and `sites`
    are where it may be typed."""

    value: str = Field(repr=False)
    apps: list[str]
    sites: list[str]
    part: Literal["user", "password", "totp"]


class Action(_Message):
    op: Literal[
        "click",
        "double_click",
        "right_click",
        "set_text",
        "type",
        "key",
        "scroll",
        "toggle",
        "expand",
        "select",
        "click_at",
        "drag",
        "open_app",
        "back",
        "home",
        "look",
        "wait",
        "keypad",
        "focus",
        "minimize",
        "maximize",
        "restore",
        "close",
        "move",
        "resize",
        "open_link",
        "wait_text",
        "long_press",
    ]
    # `keypad` enters `typed` on the screen's own 0-9 keypad, one key press per digit, and carries nothing else: a PIN
    # screen has number keys and no text field, so `set_text` and `type` have nowhere to put the value.
    target: int | None = None
    expect: Expect | None = None
    text: str | None = None
    typed: Typed | None = None
    keys: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    ms: int | None = None
    app: str | None = None
    url: str | None = None
    seconds: float | None = Field(default=None, gt=0)
    width: int | None = None
    height: int | None = None
    monitor: int | Literal["all"] | None = None  # for `look`


class Snapshot(_Message):
    """What the device sees; with `screenshot`, one frame kind 3 carrying the `seq` follows (PNG or JPEG bytes)."""

    app: str
    host: str | None
    nodes: list[Node]
    screenshot: bool
    width: int
    height: int


class ControlStart(_Message):
    type: Literal["control_start"] = "control_start"
    session: UUID
    unlock: bool
    purpose: str | None = None  # what the Agent does there, for the device's notice


class Observe(_Message):
    type: Literal["observe"] = "observe"
    seq: int
    screenshot: bool
    monitor: int | Literal["all"] | None = None


class Look(_Message):
    """A quick read-only look outside any session (no border, hold or input); answered by `Looked`, then a screen frame
    when `screenshot`."""

    type: Literal["look"] = "look"
    seq: int
    screenshot: bool
    monitor: int | Literal["all"] | None = None


class Act(_Message):
    type: Literal["act"] = "act"
    seq: int
    actions: list[Action]


class ControlEnd(_Message):
    type: Literal["control_end"] = "control_end"
    session: UUID
    reason: str


class ControlReady(_Message):
    type: Literal["control_ready"] = "control_ready"
    session: UUID
    outcome: Literal["ok", "locked", "control_off", "unlock_paused", "no_border", "not_worn", "busy"]


class Observation(Snapshot):
    type: Literal["observation"] = "observation"
    seq: int


class ActResult(_Message):
    """`done` actions ran; `stop` says why the rest did not."""

    type: Literal["act_result"] = "act_result"
    seq: int
    done: int
    stop: Literal["mismatch", "not_found", "wrong_site", "site_unknown", "failed", "blocked", "wrong_field"] | None
    detail: str | None
    observation: Snapshot


class Looked(Snapshot):
    """The answer to `Look`. Any outcome but `ok` carries an empty snapshot. `note` says why an `ok` look shows less
    than the screen (a locked PC); `failed` is a read or capture that raised (the note names the exception class)."""

    type: Literal["looked"] = "looked"
    seq: int
    outcome: Literal["ok", "stopped", "control_off", "busy", "failed"]
    note: str | None = None

    @classmethod
    def refused(
        cls, seq: int, outcome: Literal["stopped", "control_off", "busy", "failed"], note: str | None = None
    ) -> "Looked":
        return cls(
            seq=seq, outcome=outcome, note=note, app="", host=None, nodes=[], screenshot=False, width=0, height=0
        )


ControlReason = Literal["taken_back", "stopped", "error"]


class ControlEnded(_Message):
    type: Literal["control_ended"] = "control_ended"
    session: UUID
    reason: ControlReason


class BinaryFrame:
    """Binary frame: kind (1 byte) + seq (u32 little-endian) + PCM s16le mono. MIC: microphone upstream at 16 kHz
    (`seq` counts frames); TTS: local TTS downstream for sentence `seq` at `SayLocal.sample_rate`; SCREEN: a
    screenshot (PNG or JPEG bytes) for `Observation.seq`."""

    MIC = 1
    TTS = 2
    SCREEN = 3
    _HEAD = struct.Struct("<BI")

    @classmethod
    def pack(cls, kind: int, seq: int, pcm: bytes) -> bytes:
        if kind not in (cls.MIC, cls.TTS, cls.SCREEN):
            raise ValueError(f"unknown binary frame kind {kind}")
        if not 0 <= seq <= 0xFFFFFFFF:
            raise ValueError(f"binary frame seq {seq} is not a u32")
        return cls._HEAD.pack(kind, seq) + pcm

    @classmethod
    def unpack(cls, data: bytes) -> tuple[int, int, memoryview]:
        if len(data) < cls._HEAD.size:
            raise ValueError("binary frame shorter than its header")
        kind, seq = cls._HEAD.unpack_from(data)
        if kind not in (cls.MIC, cls.TTS, cls.SCREEN):
            raise ValueError(f"unknown binary frame kind {kind}")
        return kind, seq, memoryview(data)[cls._HEAD.size :]


# device.rm (the Devices page); a token of another user (Link.kt SIGNED_OUT)
SIGNED_OUT = ("removed", "not the owner")
# What a device reports; the trigger fields.
STATE_FIELDS = tuple(f for f in State.model_fields if f != "type")

_CONTROL_UP = ControlReady | Observation | ActResult | ControlEnded | Looked
_CONTROL_DOWN = ControlStart | Observe | Act | ControlEnd | Look
_VOICE_UP = (
    Utterance
    | CutIn
    | SpeechStarted
    | SpeechEnded
    | Heard
    | TtsUsing
    | TalkWanted
    | TalkEnded
    | TokensWanted
    | ProviderFailed
    | CallAnswer
    | CallDecline
    | CallHangup
)
DeviceMessage = Annotated[Hello | Auth | State | Fcm | QUEUED | _VOICE_UP | _CONTROL_UP, Field(discriminator="type")]
LinkMessage = Annotated[
    Welcome
    | Notify
    | Bye
    | Ack
    | ASKS
    | TalkStart
    | TalkMoved
    | TalkEnd
    | Tokens
    | Say
    | SayLocal
    | Stop
    | _CONTROL_DOWN,
    Field(discriminator="type"),
]
voice_types = frozenset(t.model_fields["type"].default for t in _VOICE_UP.__args__)
queued_types = frozenset(t.model_fields["type"].default for t in QUEUED.__args__)
ask_types = frozenset(t.model_fields["type"].default for t in ASKS.__args__)
# Names forwarded on device-link's /control, both ways.
control_types = frozenset(t.model_fields["type"].default for t in (*_CONTROL_UP.__args__, *_CONTROL_DOWN.__args__))
from_device = TypeAdapter(DeviceMessage)
from_link = TypeAdapter(LinkMessage)

_ID: Any = "00000000-0000-4000-8000-000000000001"
_AT: Any = "2026-12-09T08:30:00.123456Z"
SAMPLES: list[DeviceMessage | LinkMessage] = [
    Hello(
        token="<access token>",
        device_id=_ID,
        name="Pixel",
        platform="android",
        protocol=PROTOCOL,
        hardware_id="<hardware id>",
        capabilities=["voice", "control", "notifications", "location"],
        queue=_ID,
    ),
    Auth(token="<access token>"),
    State(
        screen_on=True,
        earphones=False,
        foreground_app="com.example.app",
        last_input_at=_AT,
        network="wifi",
        battery=80,
        place="Home",
    ),
    Fcm(token="<fcm token>"),
    ReadCritical(seq=2, id=_ID),
    EmergencyStop(seq=3, set=True, at=_AT),
    ApprovalDecide(seq=4, id=_ID, approve=True),
    PhoneNotification(
        seq=5,
        key="0|com.example.app|1|null|10001",
        package="com.example.app",
        app="Example",
        title="A title",
        text="A text",
        posted_at=_AT,
        can_reply=True,
    ),
    NotificationsShown(seq=6, keys=["0|com.example.app|1|null|10001"]),
    NotificationResult(seq=6, request=_ID, ok=False, detail="no reply action"),
    Location(seq=7, request=_ID, lat=37.5, lon=127.0, accuracy_m=12.5, at=_AT, error=None),
    FileResult(
        seq=8, request=_ID, ok=True, data={"text": "A line.", "next": None, "sha256": "<sha256 hex>"}, code=None
    ),
    Health(
        seq=9,
        samples=[HealthSample(kind="heart_rate", start=_AT, end=_AT, value=71.5, low=64, high=90, id="hr:1")],
        removed=["hr:0"],
    ),
    HealthResult(seq=10, request=_ID, bpm=72, at=_AT, error=None),
    HealthMeasure(request=_ID),
    TalkMoved(conversation_id=_ID, device_name="Phone", call_id=_ID),
    Ack(seq=7),
    LocationRequest(request=_ID),
    NotificationReply(request=_ID, key="0|com.example.app|1|null|10001", text="On my way"),
    NotificationDismiss(request=_ID, key="0|com.example.app|1|null|10001"),
    FileRequest(
        request=_ID,
        op="read",
        args={"path": "/storage/emulated/0/Documents/notes.txt"},
        roots=["/storage/emulated/0/Documents"],
    ),
    Welcome(device_id=_ID),
    Notify(
        state=NotifyState(
            version=7,
            reports=Reports(count=2, high=1, through=_AT),
            critical=[Critical(id=_ID, body="The front door is open", created_at=_AT)],
            stop=False,
            approvals=[ApprovalItem(id=_ID, agent="mail", summary="Send the weekly note", created_at=_AT)],
            core_down=False,
            home=Home(lat=37.5, lon=127.0, radius_m=150),
            places=[Place(name="Home", lat=37.5, lon=127.0, radius_m=150, speak=True)],
            call=Call(id=_ID, state="ringing", ring_until=_AT, device_id=None),
        )
    ),
    Bye(reason="expired"),
    Utterance(conversation_id=_ID, text="turn on the light", provider="azure", marks={"final": 310}),
    CutIn(conversation_id=_ID),
    SpeechStarted(conversation_id=_ID),
    SpeechEnded(conversation_id=_ID),
    Heard(message_id=_ID, seq=2, chars=None, first_sound_ms=420, tts="elevenlabs", settled=True),
    TtsUsing(conversation_id=_ID, index=1),
    TalkWanted(about=About(kind="critical", id=_ID)),
    CallAnswer(call_id=_ID, at=_AT),
    CallDecline(call_id=_ID),
    CallHangup(call_id=_ID),
    TalkEnded(conversation_id=_ID, reason="mic"),
    TokensWanted(stt=[0], tts=[0, 1]),
    ProviderFailed(kind="stt", index=0, why="quota_exceeded"),
    TalkStart(
        conversation_id=_ID,
        stt=[
            ProviderEntry(provider="azure"),
            ProviderEntry(provider="local", model="small"),
            ProviderEntry(provider="system"),
        ],
        tts=[
            ProviderEntry(provider="elevenlabs", model="eleven_flash_v2_5", voice="<voice id>"),
            ProviderEntry(provider="local", voice="ko"),
        ],
        call_id=_ID,
    ),
    TalkEnd(conversation_id=_ID),
    Tokens(
        stt=[EntryToken(token="<stt token>", expires_at=_AT, region="koreacentral"), None],
        tts=[None, None],
        answers=Positions(stt=[0], tts=[]),
    ),
    Say(seq=1, message_id=_ID, text="Hello."),
    SayLocal(seq=2, message_id=_ID, text="It is nine.", sample_rate=22050),
    Stop(),
    ControlStart(session=_ID, unlock=True, purpose="Pay the parking fee"),
    Observe(seq=1, screenshot=True, monitor="all"),
    Act(
        seq=2,
        actions=[
            Action(op="click", target=3, expect=Expect(role="button", name="Sign in")),
            Action(
                op="type",
                typed=Typed(value="<placeholder, not a secret>", apps=["notepad.exe"], sites=[], part="password"),
            ),
            Action(op="open_link", url="https://example.com"),
        ],
    ),
    ControlEnd(session=_ID, reason="done"),
    ControlReady(session=_ID, outcome="ok"),
    Observation(
        seq=1,
        app="notepad.exe",
        host=None,
        screenshot=True,
        width=1920,
        height=1080,
        nodes=[
            Node(
                i=0,
                parent=None,
                role="window",
                name="Untitled",
                value=None,
                states=["focused"],
                rect=(0, 0, 1920, 1080),
                rid=None,
                actions=[],
                monitor=0,
            ),
            Node(
                i=1,
                parent=0,
                role="edit",
                name="Password",
                value=None,
                states=["password"],
                rect=(10, 40, 300, 70),
                rid="pw",
                actions=["set_text"],
            ),
        ],
    ),
    ActResult(
        seq=2,
        done=1,
        stop="mismatch",
        detail="the button is now named Cancel",
        observation=Snapshot(app="notepad.exe", host=None, nodes=[], screenshot=False, width=1920, height=1080),
    ),
    ControlEnded(session=_ID, reason="taken_back"),
    Look(seq=3, screenshot=True, monitor="all"),
    Looked(
        seq=3,
        outcome="ok",
        note=None,
        app="notepad.exe",
        host=None,
        screenshot=True,
        width=1920,
        height=1080,
        nodes=[
            Node(
                i=0,
                parent=None,
                role="window",
                name="Untitled",
                value=None,
                states=["focused"],
                rect=(0, 0, 1920, 1080),
                rid=None,
                actions=[],
                monitor=0,
            )
        ],
    ),
]


def files() -> dict[str, str]:
    """Relative path -> text, as `export` writes them."""
    return {f"samples/{sample.type}.json": sample.model_dump_json(indent=2) + "\n" for sample in SAMPLES}


def export(dir: Path) -> None:
    for name, text in files().items():
        path = Path(dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
