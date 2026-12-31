"""The `voice` process over an in-memory database: fake device and Core connections (and one real socket test),
fake token endpoints, fake local STT/TTS and an injected clock. No test reaches ElevenLabs, Azure or the database."""

import asyncio
import contextlib
import gc
import itertools
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from clark.agent.voice import VoiceLink
from clark.common import config
from clark.kernel import keys
from clark.kernel.keys import secret_name
from clark.protocol import contracts
from clark.protocol.contracts import (
    About,
    BinaryFrame,
    CallAnswer,
    CallDecline,
    CallHangup,
    CutIn,
    Heard,
    ProviderFailed,
    SpeechEnded,
    SpeechStarted,
    TalkEnded,
    TalkWanted,
    TokensWanted,
    TtsUsing,
    Utterance,
)
from clark.protocol.voice_link import CoreSpan, CoreStop, CoreTurn
from clark.voice import device_choice, providers, server, speech, tokens
from clark.voice.local_stt import Final, Onset, Word
from clark.voice.server import Voice

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
CORE = str(uuid.uuid4())
A, B = str(uuid.uuid4()), str(uuid.uuid4())
WAIT = 5  # test-only bound on a socket answer
KEY = {"X-Clark-Key": "test-control-key"}


@pytest.fixture(autouse=True)
def control_key(monkeypatch):
    """No test reads the installed Clark's keyring."""
    monkeypatch.setattr(config, "control_key", lambda: KEY["X-Clark-Key"])


class FakeDb:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {
            "agents": [{"id": CORE, "human_channel": True}],
            "devices": [device(A, "desk", "windows"), device(B, "phone", "android")],
            "settings": [
                {"key": "voice.stt", "value": [{"provider": "local"}]},
                {"key": "voice.tts", "value": [{"provider": "local"}]},
                {"key": "notify.home", "value": {"lat": 1, "lon": 2, "radius_m": 150}},
            ],
        }
        self.ids = itertools.count(1)
        self.rpcs: list[tuple[str, dict]] = []  # every rpc made, in order
        self.answers: dict[str, object] = {}  # rpc name -> what it returns

    @staticmethod
    def _match(row, is_null=(), in_=None, gt=None, **eq):
        return (
            all(row.get(k) == v for k, v in eq.items())
            and all(row.get(k) is None for k in is_null)
            and all(row.get(k) in v for k, v in (in_ or {}).items())
            and all(row.get(k) is not None and row[k] > v for k, v in (gt or {}).items())
        )

    async def select(self, table, *, order=None, columns="*", **match):
        rows = [dict(r) for r in self.tables.get(table, []) if self._match(r, **match)]
        return sorted(rows, key=lambda r: r[order]) if order else rows

    async def insert(self, table, row):
        n = next(self.ids)
        row = {"id": n if table == "voice_turns" else str(uuid.uuid4()), "created_at": f"{T0.isoformat()}{n:04}", **row}
        if table == "messages":
            row = {"label": None, "cut": False, "unheard": False, "from_agent": None, **row}
        if table == "conversations":
            row = {"closed_at": None, "close_reason": None, "opened_at": T0.isoformat(), **row}
        self.tables.setdefault(table, []).append(row)
        return dict(row)

    async def update(self, table, values, **match):
        if table == "message_delivery":  # the fake keeps a message as one `messages` row
            table, match = "messages", {("id" if k == "message_id" else k): v for k, v in match.items()}
        rows = [r for r in self.tables.get(table, []) if self._match(r, **match)]
        for r in rows:
            r.update(values)
        return [dict(r) for r in rows]

    async def insert_new(self, table, row, key):
        return None if self.rows(table, **{key: row[key]}) else await self.insert(table, row)

    async def rpc(self, name, **args):
        self.rpcs.append((name, args))
        return self.answers.get(name)

    async def setting(self, key):
        (row,) = await self.select("settings", key=key)
        return row["value"]

    async def core(self):
        return self.tables["agents"][0]

    def rows(self, table, **match):
        return [r for r in self.tables.get(table, []) if self._match(r, **match)]


def device(id_, name, platform, earphones=False, at_home=True):
    return {
        "id": id_,
        "name": name,
        "platform": platform,
        "earphones": earphones,
        "at_home": at_home,
        "connected_at": T0.isoformat(),
        "disconnected_at": None,
        "state_at": T0.isoformat(),
    }


def pool_key(id_, provider, region=None):
    return {
        "id": id_,
        "provider": provider,
        "kind": "api_key",
        "label": id_,
        "priority": 1,
        "broken": None,
        "region": region,
    }


class FakeWs:
    def __init__(self):
        self.sent: list = []
        self.closed = False

    async def close(self):
        self.closed = True

    async def send(self, data):
        self.sent.append(json.loads(data) if isinstance(data, str) else data)

    def types(self):
        return [m["type"] if isinstance(m, dict) else "audio" for m in self.sent]

    def of(self, kind):
        return [m for m in self.sent if isinstance(m, dict) and m["type"] == kind]


class FakeTts:
    async def speak(self, text, voice):
        self.__dict__.setdefault("voices", []).append(voice)
        self.__dict__.setdefault("texts", []).append(text)
        return 24000, [b"\x01\x00" * 4, b"\x02\x00" * 4]


class FakeStt:
    def __init__(self):
        self.events: list = []
        self.resets = 0

    def reset(self):
        self.resets += 1

    async def feed(self, frame, clark_speaking):
        self.clark_speaking = clark_speaking
        events, self.events = self.events, []
        return events


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def gate(monkeypatch):
    answer = {"ok": True, "calls": 0}

    async def eligible(db, now):
        answer["calls"] += 1
        return answer["ok"], "test"

    monkeypatch.setattr(server.voice_gate, "eligible", eligible)
    return answer


@pytest.fixture
def v(gate):
    return Voice(FakeDb(), local_stt=FakeStt(), local_tts=FakeTts(), clock=Clock())


async def connected(v, *ids):
    out = []
    for id_ in ids:
        ws = FakeWs()
        await v.device_connected(id_, ws)
        out.append(ws)
    await drain(v)  # the token rounds run in the background
    return out


async def core_link(v):
    ws = FakeWs()
    await v.core_connected(ws)
    return ws


async def talk(v, device_id):
    v.db.tables.setdefault("talk_requests", []).append(
        {
            "id": str(uuid.uuid4()),
            "action": "start",
            "device_id": device_id,
            "created_at": v.clock().isoformat(),
            "handled_at": None,
        }
    )
    await v.requests()
    return v.conv.current[0]


def core_row(v, text=""):
    """Core's [Conversation] span row, as the executor inserts it."""
    row = {
        "id": str(uuid.uuid4()),
        "from_agent": CORE,
        "to_agent": None,
        "label": "conversation",
        "body": text,
        "cut": False,
        "unheard": False,
        "created_at": v.clock().isoformat() + "9999",
    }
    v.db.tables.setdefault("messages", []).append(row)
    return row["id"]


async def span(v, text, reply_to=None, end=True, message_id=None):
    message_id = message_id or core_row(v, text)
    await v.from_core(CoreSpan(message_id=message_id, reply_to=reply_to, text=text, start=True, end=False))
    if end:
        await v.from_core(CoreSpan(message_id=message_id, reply_to=reply_to, text="", start=False, end=True))
    await sent(v)
    return message_id


async def sent(v):
    """What the open conversation's maker and sender hold has gone to the device (or was dropped)."""
    if v.conv.current is not None:
        await v.speech.speaker.making.join()
        await v.speech.speaker.outbox.join()


# --- talk requests, utterances


async def test_talk_request_opens_and_moves(gate):
    """Over real sockets: a device and Core connect, a talk request opens on the desk, a second request moves it."""
    v = Voice(FakeDb(), clock=Clock())
    async with server.listen(v, "127.0.0.1", 0) as srv:
        base = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        async with httpx.AsyncClient() as http:
            assert (await http.get(base.replace("ws", "http") + "/alive")).status_code == 200
            assert (await http.get(base.replace("ws", "http") + "/other")).status_code == 404
        async with (
            connect(f"{base}/device/{A}", additional_headers=KEY) as da,
            connect(f"{base}/device/{B}", additional_headers=KEY) as db_,
            connect(f"{base}/core", additional_headers=KEY) as core,
        ):

            async def recv(ws):
                return json.loads(await asyncio.wait_for(ws.recv(), WAIT))

            assert (await recv(core)) == {"type": "voice_state", "open": False, "device_name": None}
            assert (await recv(da))["type"] == "tokens" and (await recv(db_))["type"] == "tokens"
            first = await talk(v, A)
            assert [(await recv(da))["type"] for _ in range(2)] == ["talk_start", "tokens"]  # the fresh round follows
            assert (await recv(core)) == {"type": "voice_state", "open": True, "device_name": "desk"}
            await talk(v, B)
            assert (await recv(da)) == {"type": "talk_end", "conversation_id": first}
            assert [(await recv(db_))["type"] for _ in range(2)] == ["talk_start", "tokens"]
            assert (await recv(core))["open"] is False
            assert (await recv(core)) == {"type": "voice_state", "open": True, "device_name": "phone"}
            old, new = v.db.tables["conversations"]
            assert (old["id"], old["device_id"], old["close_reason"]) == (first, A, "moved") and old["closed_at"]
            assert new["device_id"] == B and new["closed_at"] is None
            assert all(r["handled_at"] for r in v.db.tables["talk_requests"])
    assert new["close_reason"] == "dropped"  # the phone's relay connection went away


async def test_talk_end_request_closes(v):
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    v.db.tables["talk_requests"].append(
        {"id": "r2", "action": "end", "device_id": A, "created_at": "z", "handled_at": None}
    )
    await v.requests()
    assert v.conv.current is None and da.of("talk_end")[0]["conversation_id"] == cid
    assert v.db.tables["conversations"][0]["close_reason"] == "owner"


async def test_side_key_opens_on_that_device_once(v):
    """TalkWanted (the phone's assist gesture) opens there as a talk request does; a second one while open changes
    nothing."""
    (da,) = await connected(v, A)
    await v.from_device(A, TalkWanted())
    cid = v.conv.current[0]
    assert v.conv.current[1] == A and da.of("talk_start")[0]["conversation_id"] == cid
    await v.from_device(A, TalkWanted())
    assert v.conv.current[0] == cid and len(da.of("talk_start")) == 1


async def test_utterance_becomes_owner_message_and_wakes_core(v):
    await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    await v.from_device(A, CutIn(conversation_id=cid))  # the owner started speaking
    await v.from_device(A, Utterance(conversation_id=cid, text="불 켜줘", provider="azure", marks={"final": 300}))
    (msg,) = v.db.rows("messages")
    assert (msg["to_agent"], msg["body"], msg["spoken"], msg["device_id"]) == (CORE, "불 켜줘", True, A)
    assert core.of("voice_owner") == [{"type": "voice_owner", "message_id": msg["id"]}]
    (turn,) = v.db.rows("voice_turns")
    assert (turn["conversation_id"], turn["message_id"], turn["stt"]) == (cid, msg["id"], "azure")
    assert turn["marks"]["final"] == 300 and "core_signalled" in turn["marks"]
    assert not v.conv._busy["owner"]
    # Core answers: the turn gets its first-sentence and first-audio marks.
    reply = await span(v, "네, 켰어요.", reply_to=msg["id"])
    assert {"first_sentence", "first_audio_sent"} <= set(turn["marks"])
    assert v.speech.local_tts.texts == ["네, 켰어요."]
    # The first sound: its mark and the provider that played it, in the turn's row.
    await v.from_device(A, Heard(message_id=reply, seq=0, chars=None, settled=True, first_sound_ms=420, tts="local"))
    await drain(v)
    (turn,) = v.db.rows("voice_turns")
    assert (turn["marks"]["first_sound"], turn["tts"]) == (420, "local")
    assert v.speech.local_tts.voices == [
        providers.SUPERTONIC_VOICE
    ]  # the local entry names no voice: the Korean default


async def test_local_stt_final_is_an_utterance(v):
    await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    v.owner.local_stt.events = [Onset(), Final("안녕", {"final": 250})]
    await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320))
    (msg,) = v.db.rows("messages")
    assert msg["body"] == "안녕" and msg["spoken"] and core.of("voice_owner")
    assert v.db.rows("voice_turns")[0]["stt"] == "local"


async def test_local_utterance_without_words_ends_the_owner_turn(v):
    """A cough: Onset, then a Final with no text. The owner is no longer speaking (the silence close can come);
    nothing is stored or signalled."""
    await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    v.owner.local_stt.events = [Onset()]
    await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320))
    assert v.conv._busy["owner"]
    v.owner.local_stt.events = [Final("", {"final": 200})]
    await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 1, b"\x00\x00" * 320))
    assert not v.conv._busy["owner"]
    assert v.db.rows("messages") == [] and "voice_turns" not in v.db.tables and core.of("voice_owner") == []


async def test_stt_events_from_before_a_reset_are_dropped(v):
    """A decode in flight when the conversation closes: its Final belongs to no conversation and is dropped."""
    await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    entered, release = asyncio.Event(), asyncio.Event()
    feed = v.owner.local_stt.feed

    async def blocking(frame, clark_speaking):
        entered.set()
        await release.wait()
        return await feed(frame, clark_speaking)

    v.owner.local_stt.feed = blocking
    v.owner.local_stt.events = [Final("늦은 말", {"final": 200})]
    task = asyncio.create_task(v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320)))
    await asyncio.wait_for(entered.wait(), WAIT)
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    release.set()
    await task
    assert v.db.rows("messages") == [] and core.of("voice_owner") == []


async def test_local_stt_reset_per_conversation(v):
    """Half an utterance never carries into the next conversation."""
    await connected(v, A)
    cid = await talk(v, A)
    assert v.owner.local_stt.resets == 1
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    assert v.owner.local_stt.resets == 2


# --- voice reports (D-BO)


async def test_typed_answer_without_conversation_is_chat_only(v, gate):
    (da,) = await connected(v, A)
    sent = list(da.sent)
    message_id = await span(v, "답했어요.", reply_to=uuid.uuid4())
    assert gate["calls"] == 0 and da.sent == sent and "conversations" not in v.db.tables
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False


async def test_report_spoken_when_gate_allows(v, gate):
    """At home with no event: the phone gets it (condition 2), a conversation opens there and the span is spoken."""
    da, dp = await connected(v, A, B)
    core = await core_link(v)
    message_id = core_row(v, "메일이 왔어요. 두 통이에요.")
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="메일이 왔어요. 두", start=True, end=False))
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text=" 통이에요.", start=False, end=False))
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="", start=False, end=True))
    await sent(v)
    assert gate["calls"] == 1 and da.of("talk_start") == []
    assert [t for t in dp.types()[1:] if t != "tokens"] == [
        "talk_start",
        "say_local",
        "audio",
        "audio",
        "say_local",
        "audio",
        "audio",
    ]
    assert [m["seq"] for m in dp.of("say_local")] == [0, 1]
    assert all(m["text"] for m in dp.of("say_local"))
    assert v.speech.local_tts.texts == ["메일이 왔어요.", "두 통이에요."]
    assert BinaryFrame.unpack(next(m for m in dp.sent if isinstance(m, bytes)))[:2] == (BinaryFrame.TTS, 0)
    assert v.db.tables["conversations"][0]["device_id"] == B
    assert core.of("voice_state")[-1] == {"type": "voice_state", "open": True, "device_name": "phone"}
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False


async def test_report_opens_before_its_row_exists(v, gate):
    """Core sends a report's start before its row is inserted; `conversations.opened_by` references that row,
    so it is written at the span's next piece, which Core sends only after the insert."""

    def references(values):
        if values.get("opened_by") and not v.db.rows("messages", id=values["opened_by"]):
            raise RuntimeError("conversations_opened_by_fkey")  # the foreign key, as the database enforces it

    insert, update = v.db.insert, v.db.update

    async def checked_insert(table, row):
        if table == "conversations":
            references(row)
        return await insert(table, row)

    async def checked_update(table, values, **match):
        if table == "conversations":
            references(values)
        return await update(table, values, **match)

    v.db.insert, v.db.update = checked_insert, checked_update
    (da,) = await connected(v, A)
    message_id = str(uuid.uuid4())
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="회의가 끝났어요.", start=True, end=False))
    assert v.conv.current is not None and v.db.tables["conversations"][0].get("opened_by") is None
    core_row(v, "회의가 끝났어요.")  # Core's insert lands
    v.db.tables["messages"][-1]["id"] = message_id
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="", start=False, end=True))
    await sent(v)
    assert v.db.tables["conversations"][0]["opened_by"] == message_id
    assert len(da.of("say_local")) == 1 and v.db.rows("messages", id=message_id)[0]["unheard"] is False


async def test_report_unheard_when_gate_refuses(v, gate):
    gate["ok"] = False
    (da,) = await connected(v, A)
    message_id = await span(v, "회의가 끝났어요.", end=False)
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False  # only when the span ends
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="", start=False, end=True))
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True
    assert "conversations" not in v.db.tables and da.of("talk_start") == []


# --- cutting in


async def test_speaker_cut_needs_words(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    first = await span(v, "First sentence. Second sentence.")
    second = await span(v, "Later.")
    assert [m["seq"] for m in da.of("say_local")] == [0, 1, 2]
    await v.from_device(A, Heard(message_id=first, seq=0, chars=None, settled=True, first_sound_ms=None))
    await v.from_device(A, Heard(message_id=first, seq=1, chars=3, first_sound_ms=None))
    assert da.of("stop") == []
    await v.from_device(A, CutIn(conversation_id=cid))
    assert da.types()[-1] == "stop"
    cuts = [m for m in core.sent if m["type"] in ("voice_stop", "voice_cut")]
    assert cuts == [
        {"type": "voice_stop"},
        {"type": "voice_cut", "message_id": first, "heard": 19},
        {"type": "voice_cut", "message_id": second, "heard": 0},
    ]
    # A cut span is neither spoken on nor counted unheard when the conversation ends.
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    assert not any(r["unheard"] for r in v.db.rows("messages"))


async def test_typed_interrupt_stops_voice(v):
    """A typed message interrupted Core: the speech stops at once, the span is cut at the heard point, and the
    end piece of the cancelled run speaks no fragment. Core stopped itself: no `voice_stop` comes back."""
    (da,) = await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    first = await span(v, "First sentence. Second half", end=False)
    await v.from_device(A, Heard(message_id=first, seq=0, chars=None, settled=True, first_sound_ms=None))
    await v.from_core(CoreStop())
    assert da.types()[-1] == "stop"
    assert core.of("voice_cut") == [{"type": "voice_cut", "message_id": first, "heard": 15}]
    assert core.of("voice_stop") == []
    said = len(da.of("say_local"))
    await v.from_core(CoreSpan(message_id=first, reply_to=None, text="", start=False, end=True))
    await sent(v)
    assert len(da.of("say_local")) == said


async def test_local_word_cuts_like_cut_in(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    first = await span(v, "Hello there.")
    v.owner.local_stt.events = [Onset(), Word()]
    await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320))
    assert v.owner.local_stt.clark_speaking is True  # partial decodes run only while Clark speaks
    assert da.types()[-1] == "stop"
    assert core.of("voice_cut") == [{"type": "voice_cut", "message_id": first, "heard": 0}]


async def test_onset_without_words_resumes(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    first = await span(v, "One. Two.")
    await v.from_device(A, Heard(message_id=first, seq=0, chars=2, first_sound_ms=None))
    v.owner.local_stt.events = [Onset()]  # a cough: no word
    await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320))
    assert da.of("stop") == [] and core.of("voice_stop") == [] and core.of("voice_cut") == []
    await v.from_device(A, Heard(message_id=first, seq=0, chars=None, settled=True, first_sound_ms=None))
    await v.from_device(A, Heard(message_id=first, seq=1, chars=None, settled=True, first_sound_ms=None))
    assert not v.conv._busy["clark"]


# --- closing


async def test_unheard_after_drop_counts(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    heard = await span(v, "Heard.")
    partly = await span(v, "Partly heard. Never played.")
    await v.from_device(A, Heard(message_id=heard, seq=0, chars=None, settled=True, first_sound_ms=None))
    await v.from_device(A, Heard(message_id=partly, seq=1, chars=None, settled=True, first_sound_ms=None))
    await v.device_gone(A, da)
    assert v.db.tables["conversations"][0]["close_reason"] == "dropped" and v.conv.current is None
    assert v.db.rows("messages", id=heard)[0]["unheard"] is False
    assert v.db.rows("messages", id=partly)[0]["unheard"] is True
    assert core.of("voice_state")[-1]["open"] is False


async def test_spans_are_marked_unheard_before_the_conversation_closes(v):
    """The report ladder reads a closed conversation as 'the owner heard what is not marked': the marks come first."""
    await connected(v, A)
    first = await talk(v, A)
    message_id = await span(v, "Never played.")
    update, order = v.db.update, []

    async def recording(table, values, **match):
        order.append(table)
        return await update(table, values, **match)

    v.db.update = recording
    await v.from_device(A, TalkEnded(conversation_id=first, reason="mic"))
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True
    assert order.index("message_delivery") < order.index("conversations")


async def test_restart_closes_open_conversation(v):
    """`voice` starts with an open row: closed; Core's spans after the owner's last spoken message count unheard."""
    v.db.tables["conversations"] = [
        {"id": "c1", "device_id": A, "opened_at": "2026-12-10T11:00", "closed_at": None, "close_reason": None}
    ]
    old = core_row(v, "Old answer.")
    v.db.tables["messages"][-1]["created_at"] = "2026-12-10T11:01"
    v.db.tables["messages"].append(
        {
            "id": "o1",
            "from_agent": None,
            "to_agent": CORE,
            "spoken": True,
            "device_id": A,
            "body": "and?",
            "created_at": "2026-12-10T11:02",
        }
    )
    new = core_row(v, "Half way through")
    v.db.tables["messages"][-1]["created_at"] = "2026-12-10T11:03"
    await v.rows.recover()
    assert v.db.tables["conversations"][0]["close_reason"] == "restart"
    assert v.db.rows("messages", id=old)[0]["unheard"] is False
    assert v.db.rows("messages", id=new)[0]["unheard"] is True


async def test_restart_marks_opening_report_unless_cut(v):
    """The voice report that opened the conversation (older than `opened_at`) is unheard after a restart, also when
    the owner spoke since, as `_close` would mark it; a report the owner cut is not."""
    for cut in (False, True):
        report = core_row(v, "Report.")
        v.db.tables["messages"][-1].update(created_at="2026-12-10T10:59", cut=cut)
        v.db.tables["conversations"] = [
            {
                "id": "c1",
                "device_id": A,
                "opened_at": "2026-12-10T11:00",
                "closed_at": None,
                "close_reason": None,
                "opened_by": report,
            }
        ]
        v.db.tables["messages"].append(
            {
                "id": str(uuid.uuid4()),
                "from_agent": None,
                "to_agent": CORE,
                "spoken": True,
                "device_id": A,
                "body": "ok",
                "created_at": "2026-12-10T11:01",
            }
        )
        await v.rows.recover()
        assert v.db.rows("messages", id=report)[0]["unheard"] is not cut


async def test_cloud_utterance_across_the_silence_mark_is_kept(v):
    """Cloud STT: a 20 s pause, then a 12 s utterance across the 30 s mark. The device's onset stops the silence
    clock, so the conversation stays open and the utterance is stored in it; the clock runs again from its end."""
    await connected(v, A)
    cid = await talk(v, A)
    v.clock.now = T0 + timedelta(seconds=20)
    await v.from_device(A, SpeechStarted(conversation_id=cid))
    v.clock.now = T0 + timedelta(seconds=31)
    await v.tick()
    assert v.conv.current is not None
    v.clock.now = T0 + timedelta(seconds=32)
    await v.from_device(A, SpeechEnded(conversation_id=cid))
    await v.from_device(
        A, Utterance(conversation_id=cid, text="길게 말했어", provider="elevenlabs", marks={"final": 300})
    )
    assert v.db.rows("messages")[0]["body"] == "길게 말했어"
    assert v.db.rows("voice_turns")[0]["conversation_id"] == cid
    v.clock.now = T0 + timedelta(seconds=61)
    await v.tick()
    assert v.conv.current is not None
    v.clock.now = T0 + timedelta(seconds=62)
    await v.tick()
    assert v.conv.current is None


async def test_speech_end_without_words_ends_the_owner_turn(v):
    """A word cut Clark, then the provider's final held no word (no utterance): the device's end of speech ends the
    owner's turn, and a partial arriving after it does not start the turn again."""
    await connected(v, A)
    cid = await talk(v, A)
    await span(v, "Hello there.")
    await v.from_device(A, SpeechStarted(conversation_id=cid))
    await v.from_device(A, CutIn(conversation_id=cid))
    assert v.conv._busy["owner"]
    await v.from_device(A, SpeechEnded(conversation_id=cid))
    assert not v.conv._busy["owner"]
    await v.from_device(A, CutIn(conversation_id=cid))  # a late partial
    assert not v.conv._busy["owner"]
    v.clock.now = T0 + timedelta(seconds=30)
    await v.tick()
    assert v.conv.current is None


async def test_a_dropped_sentence_settles(gate):
    """The device dropped a sentence it could not say (no TTS entry left): its settled Heard ends Clark's speaking,
    so the silence clock runs; nothing of it was heard, so the span counts unheard when the conversation closes."""
    v = Voice(FakeDb(), clock=Clock())  # no local TTS: sentences go as `say`
    await connected(v, A)
    await talk(v, A)
    message_id = await span(v, "One. Two.")
    assert v.conv._busy["clark"]
    await v.from_device(A, Heard(message_id=message_id, seq=0, chars=None, first_sound_ms=None, settled=True))
    await v.from_device(A, Heard(message_id=message_id, seq=1, chars=0, first_sound_ms=None, settled=True))
    assert not v.conv._busy["clark"]
    v.clock.now = T0 + timedelta(seconds=30)
    await v.tick()
    assert v.conv.current is None and v.db.rows("messages", id=message_id)[0]["unheard"] is True


class SilentTts(FakeTts):
    async def speak(self, text, voice):
        return 24000, []


async def test_a_local_sentence_without_frames_settles(gate):
    """A sentence with nothing to say ("^^", an emoji split off): settled and counted heard, never sent to the
    device (which would hold it and cut-in on it); the span is not unheard and a later word cuts nothing."""
    v = Voice(FakeDb(), local_tts=SilentTts(), clock=Clock())
    (da,) = await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    message_id = await span(v, "^^")
    assert not v.conv._busy["clark"] and da.of("say_local") == []
    await v.from_device(A, CutIn(conversation_id=cid))
    assert core.of("voice_stop") == [] and core.of("voice_cut") == []
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False


async def test_open_takes_the_talks_first_tts_entry(gate, monkeypatch):
    """Sentences right after the open follow the talk's own first TTS entry, not a guess from an older round."""

    async def token(entry, kind, store):
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(days=1))

    monkeypatch.setattr(tokens, "mint", token)
    v = Voice(FakeDb(), local_tts=FakeTts(), clock=Clock())
    (da,) = await connected(v, A)  # the connect round saw `local` first
    v.db.tables["settings"][1]["value"] = [{"provider": "elevenlabs"}]
    await talk(v, A)
    await span(v, "Cloud.")
    assert [m["text"] for m in da.of("say")] == ["Cloud."] and da.of("say_local") == []


async def test_the_device_tts_entry_picks_say_or_say_local(gate, monkeypatch):
    """The device fell back from its cloud TTS entry to `local`: the next sentences go as `say_local` with frames."""

    async def token(entry, kind, store):
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(days=1))

    monkeypatch.setattr(tokens, "mint", token)
    db = FakeDb()
    db.tables["settings"][1]["value"] = [{"provider": "elevenlabs"}, {"provider": "local"}]
    v = Voice(db, local_tts=FakeTts(), clock=Clock())
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    await span(v, "Cloud.")
    assert [m["text"] for m in da.of("say")] == ["Cloud."]
    await v.from_device(A, TtsUsing(conversation_id=cid, index=1))
    await span(v, "Local.")
    assert v.speech.local_tts.texts == ["Local."] and len(da.of("say")) == 1
    await v.from_device(A, TtsUsing(conversation_id=cid, index=0))
    await span(v, "Cloud again.")
    assert [m["text"] for m in da.of("say")] == ["Cloud.", "Cloud again."]


async def test_silence_closes(v):
    (da,) = await connected(v, A)
    await talk(v, A)
    v.clock.now = T0 + timedelta(seconds=29)
    await v.tick()
    assert v.conv.current is not None
    v.clock.now = T0 + timedelta(seconds=30)
    await v.tick()
    assert v.conv.current is None and len(da.of("talk_end")) == 1
    assert v.db.tables["conversations"][0]["close_reason"] == "silence"


# --- tokens


async def test_tokens_never_logged(gate, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = {"el": "KEY-EL-123", "az": "KEY-AZ-456"}

    def answer(request):
        if request.url.host == "api.elevenlabs.io":
            return httpx.Response(200, json={"token": f"sutkn_{request.url.path.rsplit('/', 1)[1]}_SECRET"})
        return httpx.Response(200, text="eyJAZURE_SECRET")

    monkeypatch.setattr(tokens, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(keys, "secret", {secret_name("k-el"): "KEY-EL-123", secret_name("k-az"): "KEY-AZ-456"}.get)
    db = FakeDb()
    db.tables["api_keys"] = [pool_key("k-el", "elevenlabs"), pool_key("k-az", "azure", "koreacentral")]
    db.tables["settings"] = [
        {"key": "voice.stt", "value": [{"provider": "elevenlabs"}, {"provider": "azure"}, {"provider": "local"}]},
        {"key": "voice.tts", "value": [{"provider": "elevenlabs"}]},
    ]
    v = Voice(db, clock=Clock())
    (da,) = await connected(v, A)
    (t,) = da.of("tokens")
    assert [e and e["token"] for e in t["stt"]] == ["sutkn_realtime_scribe_SECRET", "eyJAZURE_SECRET", None]
    assert [e and e["region"] for e in t["stt"]] == [None, "koreacentral", None]  # the Azure token names its region
    assert [e and e["token"] for e in t["tts"]] == ["sutkn_tts_websocket_SECRET"]
    cid = await talk(v, A)
    await drain(v)  # the fresh round after TalkStart
    assert da.types()[-2:] == ["talk_start", "tokens"]
    await v.from_device(A, TokensWanted(stt=[0], tts=[0]))
    await drain(v)
    t = da.of("tokens")[-1]
    assert t["stt"][0]["token"] == "sutkn_realtime_scribe_SECRET" and t["stt"][1:] == [None, None]
    assert t["answers"] == {"stt": [0], "tts": [0]}  # the device matches the answer exactly
    assert da.of("tokens")[0]["answers"] is None  # the round on connect: a full round
    assert db.rows("messages", kind="error") == []
    # A cloud TTS entry has a token: sentences go as `say` for the device's TTS.
    await span(v, "Hi.")
    assert da.of("say")[0]["text"] == "Hi."
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    shown = caplog.text + repr(db.tables) + repr(contracts.from_link.validate_python(t))
    for s in ["SECRET", *secrets.values()]:
        assert s not in shown


async def test_system_entry_gets_no_token(gate, monkeypatch):
    """A `system` entry (Windows speech) needs no token and has no server voice: nothing is minted for it, the
    device's own entry says every sentence, and its utterances are the owner's words like any other."""
    minted = []

    async def mint(entry, kind, store):
        minted.append(entry.provider)
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(minutes=10))

    monkeypatch.setattr(tokens, "mint", mint)
    db = FakeDb()
    db.tables["settings"] = [
        {"key": "voice.stt", "value": [{"provider": "system"}, {"provider": "local"}]},
        {"key": "voice.tts", "value": [{"provider": "system", "voice": "Microsoft Heami"}, {"provider": "local"}]},
    ]
    v = Voice(db, clock=Clock())
    (da,) = await connected(v, A)
    await core_link(v)
    cid = await talk(v, A)
    await drain(v)
    assert minted == []
    (start,) = da.of("talk_start")
    assert [e["provider"] for e in start["stt"]] == ["system", "local"]
    assert start["tts"][0]["voice"] == "Microsoft Heami"
    assert all(e is None for t in da.of("tokens") for e in t["stt"] + t["tts"])
    assert v.entries.local_voice is None  # no `say_local`: the device speaks it
    await span(v, "Hi.")
    assert da.of("say")[0]["text"] == "Hi." and not da.of("say_local")
    await v.from_device(A, Utterance(conversation_id=cid, text="불 켜줘", provider="system", marks={"final": 310}))
    assert v.db.rows("messages", body="불 켜줘")


async def test_system_entry_without_voice_names_none():
    assert providers.VoiceEntry(provider="system").for_device(tts=True).voice is None


async def test_provider_failure_reported_to_core(v, monkeypatch):
    """A device's provider failure (D-I4) reaches Core as an error: the device's name, the entry and the kind of error;
    the device sends one per run of failures."""

    async def mint(entry, kind, store):
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(minutes=10))

    monkeypatch.setattr(tokens, "mint", mint)
    v.db.tables["settings"][0]["value"] = [{"provider": "elevenlabs"}, {"provider": "local"}]
    await connected(v, A)
    await talk(v, A)
    await v.from_device(A, ProviderFailed(kind="stt", index=0, why="quota_exceeded\x1b[2J"))
    (error,) = v.db.rows("messages", kind="error")
    assert (error["from_agent"], error["to_agent"]) == (CORE, CORE)
    assert error["body"] == (
        "Voice: on device desk, voice.stt entry 1 (elevenlabs) failed: quota_exceeded. The device uses the next entry."
    )


async def test_partial_token_round_does_not_end_a_failure_run(gate, monkeypatch):
    monkeypatch.setattr(
        tokens,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"token": "t"}))),
    )
    monkeypatch.setattr(keys, "secret", {secret_name("k-el"): "KEY"}.get)
    db = FakeDb()
    db.tables["api_keys"] = [pool_key("k-el", "elevenlabs")]  # no Azure key: entry 0 fails
    db.tables["settings"][1]["value"] = [{"provider": "azure"}, {"provider": "elevenlabs"}]
    v = Voice(db, clock=Clock())
    await connected(v, A)
    await v.from_device(A, TokensWanted(stt=[], tts=[1]))  # nothing failed, but the failing entry was not asked
    await v.from_device(A, TokensWanted(stt=[], tts=[0]))
    await drain(v)
    (error,) = db.rows("messages", kind="error")
    assert "voice.tts entry 1 (azure): no usable key" in error["body"]  # no key name, no key value


async def test_failed_token_round_still_answers(v, monkeypatch, caplog):
    """The settings read fails: the device still gets its answer (each asked position None), and the error is logged."""
    (da,) = await connected(v, A)

    async def broken():
        raise RuntimeError("settings unreadable")

    monkeypatch.setattr(v.tokens, "entries", broken)
    await v.from_device(A, TokensWanted(stt=[0], tts=[1]))
    await drain(v)
    t = da.of("tokens")[-1]
    assert t == {"type": "tokens", "stt": [], "tts": [], "answers": {"stt": [0], "tts": [1]}}
    assert "settings unreadable" in caplog.text


# --- races and spans nobody heard (review fixes)


class BlockingTts(FakeTts):
    def __init__(self):
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    async def speak(self, text, voice):
        self.entered.set()
        await self.release.wait()
        return await super().speak(text, voice)


async def blocked_span(v, text):
    """A span whose first sentence is held in the local TTS; returns (message id, the task feeding it)."""
    message_id = core_row(v, text)
    task = asyncio.create_task(
        v.from_core(CoreSpan(message_id=message_id, reply_to=None, text=text, start=True, end=True))
    )
    await asyncio.wait_for(v.speech.local_tts.entered.wait(), WAIT)
    return message_id, task


async def test_no_sentence_after_cut(gate):
    v = Voice(FakeDb(), local_tts=BlockingTts(), clock=Clock())
    (da,) = await connected(v, A)
    await core_link(v)
    cid = await talk(v, A)
    _, task = await blocked_span(v, "One. Two.")
    await v.from_device(A, CutIn(conversation_id=cid))
    v.speech.local_tts.release.set()
    await task
    await sent(v)
    after = da.types()[da.types().index("stop") + 1 :]
    assert "say_local" not in after and "audio" not in after and "say" not in after


async def test_no_sentence_after_close(gate):
    v = Voice(FakeDb(), local_tts=BlockingTts(), clock=Clock())
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    message_id, task = await blocked_span(v, "One. Two.")
    tasks = v.speech.speaker.tasks
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    v.speech.local_tts.release.set()
    await task  # no TypeError on the closed conversation
    await asyncio.wait_for(asyncio.gather(*tasks), WAIT)  # both end; what they held is dropped
    after = da.types()[da.types().index("talk_end") + 1 :]
    assert "say_local" not in after and "audio" not in after
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True


async def test_a_stop_from_core_is_read_while_a_sentence_is_made(gate):
    v = Voice(FakeDb(), local_tts=BlockingTts(), clock=Clock())
    (da,) = await connected(v, A)
    await core_link(v)
    await talk(v, A)
    message_id = core_row(v, "One. Two.")
    await asyncio.wait_for(
        v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="One. Two.", start=True, end=True)), 1
    )
    await asyncio.wait_for(v.speech.local_tts.entered.wait(), WAIT)
    await v.from_core(CoreStop())
    assert da.types()[-1] == "stop"
    v.speech.local_tts.release.set()
    await sent(v)
    assert "say_local" not in da.types() and "audio" not in da.types()


async def test_report_and_talk_start_do_not_race(monkeypatch):
    """A talk request opens a conversation while a report waits for the gate: the report is spoken there."""
    release = asyncio.Event()

    async def eligible(db, now):
        await release.wait()
        return True, "test"

    monkeypatch.setattr(server.voice_gate, "eligible", eligible)
    v = Voice(FakeDb(), local_tts=FakeTts(), clock=Clock())
    _, dp = await connected(v, A, B)
    message_id = core_row(v, "Report.")
    report = asyncio.create_task(
        v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="Report.", start=True, end=True))
    )
    await asyncio.sleep(0)
    await talk(v, A)
    release.set()
    await report
    await sent(v)
    assert len(v.db.tables["conversations"]) == 1 and v.conv.current[1] == A
    assert v.speech.local_tts.texts == ["Report."] and dp.of("talk_start") == []


async def test_refused_report_unheard_when_core_goes(v, gate):
    gate["ok"] = False
    await connected(v, A)
    core = await core_link(v)
    message_id = await span(v, "Never ended", end=False)
    await v.core_gone(core)
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True and not v.speech.refused


async def test_core_drop_ends_its_spans(v):
    """Core's link drops mid-span: the span's end never comes, so it is unheard now and the silence clock runs."""
    (da,) = await connected(v, A)
    core = await core_link(v)
    await talk(v, A)
    await v.from_core(CoreTurn(running=True))
    done = await span(v, "Done.")
    await v.from_device(A, Heard(message_id=done, seq=0, chars=None, settled=True, first_sound_ms=None))
    open_ = await span(v, "Half", end=False)
    await v.core_gone(core)
    assert v.db.rows("messages", id=open_)[0]["unheard"] is True and open_ not in v.speech.spans
    assert v.db.rows("messages", id=done)[0]["unheard"] is False
    assert not v.conv._busy["core"] and not v.conv._busy["clark"]
    v.clock.now = T0 + timedelta(seconds=30)
    await v.tick()
    assert v.conv.current is None and len(da.of("talk_end")) == 1


async def test_core_reconnect_ends_the_old_links_spans(v):
    """Core connects again before its old link is seen as dropped: the old link's open spans end all the same."""
    await connected(v, A)
    old = await core_link(v)
    await talk(v, A)
    await v.from_core(CoreTurn(running=True))
    open_ = await span(v, "Half", end=False)
    new = await core_link(v)
    assert old.closed and v.links.core is new
    assert v.db.rows("messages", id=open_)[0]["unheard"] is True and open_ not in v.speech.spans
    assert not v.conv._busy["core"]
    await v.core_gone(old)  # the old handler's late cleanup changes nothing
    assert v.links.core is new


def failing_conversation_insert(v):
    insert = v.db.insert

    async def failing(table, row):
        if table == "conversations":
            raise OSError("database down")
        return await insert(table, row)

    v.db.insert = failing


async def test_talk_start_without_its_row_opens_nothing(v):
    """A failing request says so in its row (the op tells the owner) and does not hold back later ones."""
    (da,) = await connected(v, A)
    core = await core_link(v)
    failing_conversation_insert(v)
    v.db.tables["talk_requests"] = [
        {"id": "r1", "action": "start", "device_id": A, "created_at": "a", "handled_at": None},
        {"id": "r2", "action": "end", "device_id": A, "created_at": "b", "handled_at": None},
    ]
    await v.requests()
    assert v.conv.current is None and da.of("talk_start") == [] and core.of("voice_state")[-1]["open"] is False
    first, second = v.db.tables["talk_requests"]
    assert first["handled_at"] and first["result"] == "failed" and second["handled_at"] and second["result"] is None


async def test_a_talk_request_says_what_came_of_it(v):
    await connected(v, A)
    v.db.tables["talk_requests"] = [
        {"id": "r1", "action": "start", "device_id": B, "created_at": "a", "handled_at": None},
        {"id": "r2", "action": "start", "device_id": A, "created_at": "b", "handled_at": None},
        {"id": "r3", "action": "start", "device_id": A, "created_at": "c", "handled_at": None},  # already talking there
    ]
    await v.requests()
    assert [r["result"] for r in v.db.tables["talk_requests"]] == ["offline", "opened", "opened"]


async def test_report_without_its_row_is_unheard(v, gate):
    _, dp = await connected(v, A, B)  # the phone gets reports (condition 2)
    failing_conversation_insert(v)
    message_id = await span(v, "Report.")
    assert gate["calls"] == 1 and v.conv.current is None and dp.of("talk_start") == []
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True


async def test_core_drop_marks_each_refused_span(v, gate):
    """One failed update leaves its id for later and does not stop the others."""
    gate["ok"] = False
    await connected(v, A)
    core = await core_link(v)
    first = await span(v, "One", end=False)
    second = await span(v, "Two", end=False)
    update = v.db.update

    async def flaky(table, values, **match):
        if match.get("message_id") == first:
            raise OSError("database down")
        return await update(table, values, **match)

    v.db.update = flaky
    await v.core_gone(core)
    assert v.db.rows("messages", id=second)[0]["unheard"] is True and v.speech.refused == {first}


async def test_open_conversation_speaks_while_lock_is_held(v):
    """A span for the open conversation does not wait for the open/close lock (a hung token request, say)."""
    await connected(v, A)
    await talk(v, A)
    await v.lock.acquire()
    try:
        await asyncio.wait_for(span(v, "Still here."), WAIT)
    finally:
        v.lock.release()
    assert v.speech.local_tts.texts == ["Still here."]


async def test_answer_to_spoken_words_without_conversation_is_unheard(v, gate):
    """The conversation ended before Core answered spoken words: the answer counts unheard (D-BO is for typed ones)."""
    await connected(v, A)
    spoken = str(uuid.uuid4())
    v.db.tables["messages"] = [
        {
            "id": spoken,
            "from_agent": None,
            "to_agent": CORE,
            "spoken": True,
            "device_id": A,
            "body": "and?",
            "created_at": "x",
        }
    ]
    message_id = await span(v, "Answer.", reply_to=uuid.UUID(spoken), end=False)
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False  # only when the span ends
    await v.from_core(CoreSpan(message_id=message_id, reply_to=uuid.UUID(spoken), text="", start=False, end=True))
    assert gate["calls"] == 0 and "conversations" not in v.db.tables
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True


async def test_close_during_utterance_keeps_its_turn(v):
    await connected(v, A)
    cid = await talk(v, A)
    entered, release = asyncio.Event(), asyncio.Event()
    insert = v.db.insert

    async def slow_insert(table, row):
        if table == "messages":
            entered.set()
            await release.wait()
        return await insert(table, row)

    v.db.insert = slow_insert
    task = asyncio.create_task(
        v.from_device(A, Utterance(conversation_id=cid, text="yes", provider="azure", marks={"final": 100}))
    )
    await asyncio.wait_for(entered.wait(), WAIT)
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    release.set()
    await task
    assert v.db.rows("voice_turns")[0]["conversation_id"] == cid


# --- final review fixes


async def drain(v):
    """The background writes (turn marks, token rounds) finish."""
    while v.tasks:
        await asyncio.gather(*list(v.tasks))


async def test_device_reconnect_closes_its_conversation(v):
    """A new link from the device means its talk ended with the old one: the conversation closes as dropped."""
    (old,) = await connected(v, A)
    cid = await talk(v, A)
    message_id = await span(v, "Never played.")
    new = FakeWs()
    await v.device_connected(A, new)
    assert v.conv.current is None and v.db.tables["conversations"][0]["close_reason"] == "dropped"
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True
    assert old.of("talk_end")[0]["conversation_id"] == cid and new.of("talk_end") == [] and old.closed


async def test_utterance_of_the_conversation_just_closed_is_kept(v):
    """The silence close crossed the device's last utterance: the owner's words are stored and Core hears them (no
    turn row, the conversation is gone); a cut-in for it stays dropped."""
    await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    v.clock.now = T0 + timedelta(seconds=30)
    await v.tick()
    assert v.conv.current is None
    await v.from_device(A, Utterance(conversation_id=cid, text="잠깐만", provider="azure", marks={"final": 300}))
    (msg,) = v.db.rows("messages")
    assert (msg["body"], msg["spoken"], msg["device_id"]) == ("잠깐만", True, A)
    assert core.of("voice_owner") == [{"type": "voice_owner", "message_id": msg["id"]}]
    assert "voice_turns" not in v.db.tables
    await v.from_device(A, CutIn(conversation_id=cid))
    assert core.of("voice_stop") == []
    await v.from_device(A, Utterance(conversation_id=uuid.uuid4(), text="older", provider="azure", marks={}))
    assert len(v.db.rows("messages")) == 1  # only the one that just closed


async def test_turn_marks_do_not_hold_up_sentences(v):
    """The hosted database's mark writes run in the background: a slow one never delays the sound."""
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    await v.from_device(A, Utterance(conversation_id=cid, text="불 켜줘", provider="azure", marks={"final": 300}))
    (msg,) = v.db.rows("messages")
    release = asyncio.Event()
    update = v.db.update

    async def slow(table, values, **match):
        if table == "voice_turns":
            await release.wait()
        return await update(table, values, **match)

    v.db.update = slow
    await asyncio.wait_for(span(v, "네.", reply_to=uuid.UUID(msg["id"])), WAIT)
    assert da.types()[-3:] == ["say_local", "audio", "audio"]
    release.set()
    await drain(v)
    (turn,) = v.db.rows("voice_turns")
    assert {"first_sentence", "first_audio_sent"} <= set(turn["marks"])


async def test_core_id_is_read_once(v):
    await connected(v, A)
    cid = await talk(v, A)
    calls = []
    core = v.db.core

    async def counted():
        calls.append(1)
        return await core()

    v.db.core = counted
    for text in ("하나", "둘"):
        await v.from_device(A, Utterance(conversation_id=cid, text=text, provider="azure", marks={}))
    assert len(calls) <= 1 and len(v.db.rows("messages")) == 2


async def test_talk_start_does_not_wait_for_token_requests(gate, monkeypatch):
    """A hung token provider never holds the open/close lock: TalkStart goes with the tokens the device holds, and
    the fresh round follows when it comes."""
    answer = asyncio.Event()
    answer.set()

    async def token(entry, kind, store):
        await answer.wait()
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(days=1))

    monkeypatch.setattr(tokens, "mint", token)
    db = FakeDb()
    db.tables["settings"][1]["value"] = [{"provider": "elevenlabs"}]
    v = Voice(db, clock=Clock())
    (da,) = await connected(v, A)
    answer.clear()  # the provider hangs from now on
    await asyncio.wait_for(talk(v, A), WAIT)
    assert da.types() == ["tokens", "talk_start"]
    await asyncio.wait_for(v.tick(), WAIT)  # the lock is free
    answer.set()
    await drain(v)
    assert da.types() == ["tokens", "talk_start", "tokens"]


async def test_talk_on_the_device_already_talking_changes_nothing(v):
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    assert await talk(v, A) == cid
    assert da.of("talk_end") == [] and len(da.of("talk_start")) == 1 and len(v.db.tables["conversations"]) == 1
    assert all(r["handled_at"] for r in v.db.tables["talk_requests"])


async def test_a_feed_waiting_when_the_conversation_closes_is_skipped(v):
    """A microphone frame queued behind a running decode when the conversation closes belongs to no conversation."""
    await connected(v, A)
    cid = await talk(v, A)
    entered, release, fed = asyncio.Event(), asyncio.Event(), []

    async def blocking(frame, clark_speaking):
        fed.append(frame)
        entered.set()
        await release.wait()
        return []

    v.owner.local_stt.feed = blocking
    first = asyncio.create_task(v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x01\x00" * 320)))
    await asyncio.wait_for(entered.wait(), WAIT)
    second = asyncio.create_task(v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 1, b"\x02\x00" * 320)))
    await asyncio.sleep(0)  # it waits behind the first
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="mic"))
    release.set()
    await asyncio.gather(first, second)
    assert fed == [b"\x01\x00" * 320]


# --- step 6 review fixes


async def test_browser_origin_refused(gate):
    """A web page in the owner's browser cannot reach `voice`: browsers always send `Origin`; Core and the relay
    send none."""
    v = Voice(FakeDb(), clock=Clock())
    async with server.listen(v, "127.0.0.1", 0) as srv:
        base = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        for path in ("/core", f"/device/{A}"):
            with pytest.raises(InvalidStatus):
                async with connect(base + path, origin="http://example.com", additional_headers=KEY):
                    pass
    assert v.links.core is None and not v.links.devices


@pytest.mark.parametrize("path", ["/core", f"/device/{A}"])
@pytest.mark.parametrize(
    "made, sent", [("test-control-key", None), ("test-control-key", "wrong"), (None, ""), (None, "x")]
)
async def test_a_link_without_the_key_is_refused(gate, monkeypatch, path, made, sent):
    """Another program on this computer cannot take Core's place: refused at the handshake (so Core's own link backs
    off), and the Core connected before stays. With no key made yet everyone is refused."""
    v = Voice(FakeDb(), clock=Clock())
    core = await core_link(v)
    monkeypatch.setattr(config, "control_key", lambda: made)
    async with server.listen(v, "127.0.0.1", 0) as srv:
        url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}{path}"
        with pytest.raises(InvalidStatus) as refused:
            async with connect(url, additional_headers={} if sent is None else {"X-Clark-Key": sent}):
                pass
        assert refused.value.response.status_code == 401
        assert v.links.core is core and not core.closed and not v.links.devices


async def test_cores_own_link_brings_the_key(gate, monkeypatch):
    """The two ends together: agent:core's `VoiceLink` is let in by the real listener."""
    monkeypatch.setattr("clark.agent.voice.control_key", lambda: KEY["X-Clark-Key"])
    v = Voice(FakeDb(), clock=Clock())
    got = asyncio.Event()

    async def ignore(*_):
        pass

    link = VoiceLink(ignore, ignore, ignore, lambda state: got.set(), ignore, lambda: None)
    async with server.listen(v, "127.0.0.1", 0) as srv:
        run = asyncio.create_task(link.run(f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/core"))
        try:
            await connected(v, A)
            for _ in range(WAIT * 100):
                if v.links.core is not None:
                    break
                await asyncio.sleep(0.01)
            await talk(v, A)
            await asyncio.wait_for(got.wait(), WAIT)
            assert link.state.open and link.state.device_name == "desk"
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)


async def test_a_talk_opens_in_three_round_trips(gate):
    """The owner waits on each: the device, then the settings while an open row is closed, then the new row."""
    v = Voice(FakeDb(), clock=Clock())
    (desk,) = await connected(v, A)
    trip, trips = asyncio.Condition(), 0
    real = {name: getattr(v.db, name) for name in ("select", "insert", "update")}

    def held(name):
        async def call(*args, **kwargs):
            async with trip:
                await trip.wait()
            return await real[name](*args, **kwargs)

        return call

    for name in real:
        setattr(v.db, name, held(name))
    talking = asyncio.create_task(v.from_device(A, TalkWanted()))
    while not desk.of("talk_start"):
        for _ in range(20):  # everything that can ask has asked
            await asyncio.sleep(0)
        trips += 1
        assert trips <= 3 and not talking.done()
        async with trip:
            trip.notify_all()
        for _ in range(20):
            await asyncio.sleep(0)
    for name, call in real.items():
        setattr(v.db, name, call)
    async with trip:
        trip.notify_all()
    await talking
    await drain(v)
    assert trips == 3


async def test_a_talk_whose_settings_are_not_read_opens_nothing(gate, monkeypatch):
    v = Voice(FakeDb(), clock=Clock())
    (desk,) = await connected(v, A)
    v.db.tables["settings"] = []
    with pytest.raises(ValueError):
        await v.from_device(A, TalkWanted())
    assert v.conv.current is None and not v.db.rows("conversations") and not desk.of("talk_start")


async def test_unknown_device_id_refused(gate):
    """A `/device/<id>` with no `devices` row is closed with 4403 before it gets any token."""
    v = Voice(FakeDb(), clock=Clock())
    async with server.listen(v, "127.0.0.1", 0) as srv:
        url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/device/{uuid.uuid4()}"
        async with connect(url, additional_headers=KEY) as ws:
            with pytest.raises(ConnectionClosed) as closed:
                await asyncio.wait_for(ws.recv(), WAIT)  # a `tokens` message would be returned here
    assert closed.value.rcvd.code == 4403 and not v.links.devices


async def test_token_round_does_not_block_device(gate, monkeypatch):
    """A token provider that never answers holds up neither the device's link nor the owner's words."""
    hang = asyncio.Event()

    async def token(entry, kind, store):
        await hang.wait()

    monkeypatch.setattr(tokens, "mint", token)
    db = FakeDb()
    db.tables["settings"][0]["value"] = [{"provider": "elevenlabs"}]
    v = Voice(db, clock=Clock())
    try:
        await asyncio.wait_for(v.device_connected(A, FakeWs()), WAIT)
        cid = await asyncio.wait_for(talk(v, A), WAIT)
        await asyncio.wait_for(v.from_device(A, TokensWanted(stt=[0], tts=[])), WAIT)
        await asyncio.wait_for(
            v.from_device(A, Utterance(conversation_id=cid, text="yes", provider="elevenlabs", marks={})), WAIT
        )
        assert [m["body"] for m in v.db.rows("messages")] == ["yes"]
    finally:
        hang.set()
        await drain(v)


async def test_gate_error_counts_report_unheard(v, monkeypatch):
    """The calendar read times out: the report is not spoken, and it counts as one."""

    async def eligible(db, now):
        raise httpx.ReadTimeout("calendar")

    monkeypatch.setattr(server.voice_gate, "eligible", eligible)
    await connected(v, A, B)
    message_id = await span(v, "The meeting ended.")
    assert v.conv.current is None and v.db.rows("messages", id=message_id)[0]["unheard"] is True


async def test_close_failure_does_not_block_next_open(v):
    """The close's row update fails once: the next open closes that row first, and the spans' unheard marks that
    failed are written on the next tick."""
    await connected(v, A)
    first = await talk(v, A)
    message_id = await span(v, "Never played.")
    update, failed = v.db.update, set()

    async def flaky(table, values, **match):
        if table not in failed:
            failed.add(table)
            raise OSError("database down")
        return await update(table, values, **match)

    v.db.update = flaky
    await v.from_device(A, TalkEnded(conversation_id=first, reason="mic"))
    assert v.conv.current is None and failed == {"conversations", "message_delivery"}
    assert v.db.rows("conversations", id=first)[0]["closed_at"] is None
    second = await talk(v, A)
    old, new = v.db.tables["conversations"]
    assert (old["id"], old["close_reason"]) == (first, "mic") and old["closed_at"]
    assert new["id"] == second and new["closed_at"] is None
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False
    await v.tick()
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is True and not v.speech.unmarked and not v.rows.unclosed


async def test_report_device_skips_device_without_voice_link(v, gate):
    """The phone's row says connected, but its relay to `voice` is not there: the report goes to the PC (B-M1)."""
    (da,) = await connected(v, A)
    message_id = await span(v, "Mail came.")
    assert v.conv.current[1] == A and len(da.of("talk_start")) == 1
    assert v.db.rows("messages", id=message_id)[0]["unheard"] is False


class LongTts(FakeTts):
    async def speak(self, text, voice):
        return 24000, [b"\x01\x00" * 480] * 150  # 3 s in 20 ms frames


class Pace:
    """A monotonic clock and a sleep that moves it; `hold` keeps every sleep waiting until it is set."""

    def __init__(self):
        self.now, self.hold, self.sleeping = 0.0, None, asyncio.Event()

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeping.set()
        if self.hold is not None:
            await self.hold.wait()
        self.now += seconds


def paced(v):
    """The open conversation's speech, long and at a fake pace."""
    pace = Pace()
    v.speech.speaker.local_tts, v.speech.speaker.monotonic, v.speech.speaker.sleep = LongTts(), pace, pace.sleep
    return pace


async def test_local_tts_paced(v):
    """Local TTS frames go no more than TTS_LEAD_MS ahead of real time, so a `stop` never waits behind seconds of
    sound in the link's buffers."""
    ws, at = FakeWs(), []
    send = ws.send

    async def timed(data):
        if isinstance(data, bytes):
            at.append(pace.now)
        await send(data)

    ws.send = timed
    await v.device_connected(A, ws)
    await talk(v, A)
    pace = paced(v)
    await span(v, "Three seconds.")
    assert len(at) == 150
    lead = speech.TTS_LEAD_MS / 1000
    assert all(i * 0.02 - (t - at[0]) <= lead + 1e-9 for i, t in enumerate(at))
    assert at[-1] - at[0] >= 2.98 - lead - 1e-9


async def test_cut_drops_queued_frames(v):
    """A cut while frames are queued: none of them reaches the device after the `stop`."""
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    pace = paced(v)
    pace.hold = asyncio.Event()
    message_id = core_row(v, "Three seconds.")
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text="Three seconds.", start=True, end=True))
    await asyncio.wait_for(pace.sleeping.wait(), WAIT)  # the sender is pacing: the rest is queued
    await v.from_device(A, CutIn(conversation_id=cid))
    pace.hold.set()
    await sent(v)
    types = da.types()
    assert "audio" not in types[types.index("stop") + 1 :] and types.count("audio") < 150


# --- calls

CALL = str(uuid.uuid4())


async def answered(v, device_id=A):
    """A ringing call that `device_id` answers and wins."""
    v.db.tables.setdefault("calls", []).append(
        {"id": CALL, "state": "connected", "end_requested_at": None, "conversation_id": None}
    )
    v.db.tables["settings"].append({"key": "call.silence_seconds", "value": 20})
    v.db.answers["call_answer"] = True
    await v.from_device(device_id, CallAnswer(call_id=CALL, at=T0 - timedelta(seconds=2)))
    return v.conv.current[0]


def call_rpcs(v):
    return [(n, a) for n, a in v.db.rpcs if n != "call_answer"]


async def test_answer_opens_call_conversation_and_tells_core(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    cid = await answered(v)
    tap = (T0 - timedelta(seconds=2)).isoformat()  # the device's tap time, not the server's clock
    assert v.db.rpcs[0] == ("call_answer", {"p_call": CALL, "p_device": A, "p_at": tap})
    assert v.conv.current == (cid, A)
    assert v.db.rows("conversations", id=cid)[0]["call_id"] == CALL
    assert v.db.rows("calls", id=CALL)[0]["conversation_id"] == cid
    assert da.of("talk_start")[0]["call_id"] == CALL
    assert core.types()[-1] == "voice_call"


async def test_losing_answer_opens_nothing(v):
    (da,) = await connected(v, A)
    core = await core_link(v)
    v.db.answers["call_answer"] = False
    await v.from_device(A, CallAnswer(call_id=CALL, at=T0))
    assert v.conv.current is None and not da.of("talk_start") and "voice_call" not in core.types()
    assert not v.db.rows("conversations")


async def test_decline_declines(v):
    await connected(v, A)
    await v.from_device(A, CallDecline(call_id=CALL))
    assert v.db.rpcs == [("call_decline", {"p_call": CALL})]
    assert not v.db.rows("events")  # refused (the fake answers None): nothing to tell


async def test_declined_core_call_tells_core(v):
    """Core learns its own call was declined (it may leave a [Report]); a declined ladder call tells it nothing."""
    await connected(v, A)
    ladder_call = str(uuid.uuid4())
    v.db.tables["calls"] = [
        {"id": CALL, "origin": "core", "reason": "the build\nbroke\x1b[2J"},
        {"id": ladder_call, "origin": "ladder", "reason": None},
    ]
    v.db.answers["call_decline"] = True
    for call_id in (CALL, ladder_call, CALL):
        await v.from_device(A, CallDecline(call_id=call_id))
    assert [(e["agent_id"], e["source"], e["body"], e["payload"], e["dedup_key"]) for e in v.db.rows("events")] == [
        (
            CORE,
            "call_declined",
            "The owner declined your call. Your reason: the build broke",
            {"call": CALL},
            f"call_declined:{CALL}",
        )
    ]


async def test_hangup_finishes_call(v):
    (da,) = await connected(v, A)
    cid = await answered(v)
    await v.from_device(A, CallHangup(call_id=str(uuid.uuid4())))  # not the open call
    assert v.conv.current is not None
    await v.from_device(A, CallHangup(call_id=CALL))
    assert v.conv.current is None and da.of("talk_end")[0]["conversation_id"] == cid
    assert v.db.rows("conversations", id=cid)[0]["close_reason"] == "owner"
    assert call_rpcs(v) == [("call_finish", {"p_call": CALL, "p_reason": "owner", "p_result": "answered"})]


async def test_failed_finish_after_hangup_is_retried_not_redialled(v):
    await connected(v, A)
    await answered(v)
    real = v.db.rpc

    async def failing_once(name, **args):
        if name == "call_finish" and not v.db.__dict__.setdefault("failed", False):
            v.db.failed = True
            raise RuntimeError("database down")
        return await real(name, **args)

    v.db.rpc = failing_once
    await v.from_device(A, CallHangup(call_id=CALL))
    assert v.conv.current is None and v.db.rows("calls", id=CALL)[0]["state"] == "connected"  # the write failed
    await v.calls()
    assert not any(n == "call_drop" for n, _ in v.db.rpcs)  # the owner hung up: it never rings again
    await v.tick()
    assert call_rpcs(v) == [("call_finish", {"p_call": CALL, "p_reason": "owner", "p_result": "answered"})]
    await v.tick()
    assert len(call_rpcs(v)) == 1  # finished once


async def test_hangup_mid_sentence_is_a_cut(v):
    """Hanging up while Clark speaks cuts the span at what was heard, as a cut-in does: a cut report
    is not retried, so the owner is not rung again. The call ends before its conversation closes: the ladder never
    reads the closed conversation's call as still live."""
    await connected(v, A)
    core = await core_link(v)
    await answered(v)
    said = await span(v, "Your build broke at noon.")
    order = []
    update, rpc = v.db.update, v.db.rpc

    async def logged_update(table, values, **match):
        if table == "conversations" and "close_reason" in values:
            order.append("closed")
        return await update(table, values, **match)

    async def logged_rpc(name, **args):
        order.append(name)
        return await rpc(name, **args)

    v.db.update, v.db.rpc = logged_update, logged_rpc
    await v.from_device(A, CallHangup(call_id=CALL))
    assert core.of("voice_cut") == [{"type": "voice_cut", "message_id": said, "heard": 0}]
    assert not v.db.rows("messages", id=said)[0]["unheard"]
    assert order == ["call_finish", "closed"]


async def test_drop_requeues_call(v):
    (da,) = await connected(v, A)
    cid = await answered(v)
    await v.device_gone(A, da)
    assert v.db.rows("conversations", id=cid)[0]["close_reason"] == "dropped"
    assert call_rpcs(v) == [("call_drop", {"p_call": CALL})]


async def test_failed_open_drops_the_answer(v):
    await connected(v, A)
    v.db.answers["call_answer"] = True

    async def broken(table, row):
        raise RuntimeError("database down")

    v.db.insert = broken
    await v.from_device(A, CallAnswer(call_id=CALL, at=T0))
    assert v.conv.current is None and call_rpcs(v) == [("call_drop", {"p_call": CALL})]


async def test_end_request_waits_for_goodbye(v):
    await connected(v, A)
    await core_link(v)
    cid = await answered(v)
    bye = await span(v, "Goodbye.")
    v.db.rows("calls", id=CALL)[0]["end_requested_at"] = T0.isoformat()
    await v.calls()
    await v.tick()
    assert v.conv.current is not None  # the goodbye is still sounding
    await span(v, "And one more thing.", end=False)  # started after the request: not waited on
    await v.from_device(A, Heard(message_id=bye, seq=0, chars=None, settled=True, first_sound_ms=None))
    await v.tick()
    assert v.conv.current is None
    assert v.db.rows("conversations", id=cid)[0]["close_reason"] == "call_end"
    assert call_rpcs(v) == [("call_finish", {"p_call": CALL, "p_reason": "call_end", "p_result": "answered"})]


async def test_end_request_with_nothing_sounding_closes_at_once(v):
    await connected(v, A)
    await answered(v)
    v.db.rows("calls", id=CALL)[0]["end_requested_at"] = T0.isoformat()
    await v.calls()
    assert v.conv.current is None


async def test_stopped_call_closes_conversation(v):
    await connected(v, A)
    cid = await answered(v)
    await v.calls()
    assert v.conv.current is not None and not call_rpcs(v)  # connected, no end asked: nothing to do
    v.db.rows("calls", id=CALL)[0]["state"] = "ended"
    await v.calls()
    assert v.conv.current is None
    assert v.db.rows("conversations", id=cid)[0]["close_reason"] == "stopped"
    assert call_rpcs(v) == [("call_finish", {"p_call": CALL, "p_reason": "stopped", "p_result": "stopped"})]


async def test_call_ended_elsewhere_closes_with_its_reason(v):
    await connected(v, A)
    cid = await answered(v)
    v.db.rows("calls", id=CALL)[0].update(state="ended", ended_reason="call_end")
    await v.calls()
    assert v.conv.current is None and v.db.rows("conversations", id=cid)[0]["close_reason"] == "call_end"


@pytest.mark.parametrize("ended", ["owner", "dropped"])
async def test_call_ended_elsewhere_never_takes_a_local_reason(v, ended):
    """A reason from the row is allowlisted: `owner` (the cut path) or `dropped` (the redial path) becomes `stopped`."""
    await connected(v, A)
    core = await core_link(v)
    cid = await answered(v)
    await span(v, "Still talking.")
    v.db.rows("calls", id=CALL)[0].update(state="ended", ended_reason=ended)
    await v.calls()
    assert v.db.rows("conversations", id=cid)[0]["close_reason"] == "stopped"
    assert not core.of("voice_cut") and not any(n == "call_drop" for n, _ in v.db.rpcs)


async def test_connected_call_without_its_conversation_is_dropped(v):
    """`voice` restarted during a call (`recover` closed its conversation): the call rings again."""
    v.db.tables["calls"] = [{"id": CALL, "state": "connected", "end_requested_at": None, "conversation_id": None}]
    await v.calls()
    assert v.db.rpcs == [("call_drop", {"p_call": CALL})]


async def test_nudge_writes_call_silence_event(v):
    await connected(v, A)
    cid = await answered(v)
    for n in (20, 30, 40):
        v.clock.now = T0 + timedelta(seconds=n)
        await v.tick()
    assert v.conv.current is not None and v.conv.current[0] == cid
    body = "Silence on the call for {} seconds. Speak, wait, or end it with call_end."
    assert [(e["agent_id"], e["source"], e["body"], e["payload"], e["dedup_key"]) for e in v.db.rows("events")] == [
        (CORE, "call_silence", body.format(n), {"call": CALL}, f"call_silence:{CALL}:{i}")
        for i, n in ((1, 20), (2, 40))
    ]


async def test_speech_ended_sends_voice_pause(v):
    """A device's end of speech is the pause's start: Core is told, for the open conversation's device only."""
    await connected(v, A, B)
    core = await core_link(v)
    cid = await talk(v, A)
    await v.from_device(B, SpeechEnded(conversation_id=cid))
    await drain(v)
    assert core.of("voice_pause") == []
    await v.from_device(A, SpeechEnded(conversation_id=cid))
    await drain(v)
    assert core.of("voice_pause") == [{"type": "voice_pause"}]
    await v.core_gone(core)
    await v.from_device(A, SpeechEnded(conversation_id=cid))  # the link is down: dropped, nothing raised
    await drain(v)


async def test_local_pause_sends_voice_pause(v):
    """Local STT's pause callback goes to Core while a conversation is open."""
    await connected(v, A)
    core = await core_link(v)
    v.owner.local_stt.on_pause()  # no conversation open
    await drain(v)
    assert core.of("voice_pause") == []
    await talk(v, A)
    v.owner.local_stt.on_pause()
    await drain(v)
    assert core.of("voice_pause") == [{"type": "voice_pause"}]


async def test_one_voice_pause_per_pause(v):
    """The device's end of speech and local STT's pause are one pause: Core hears of it once; the next speech
    starts a new one."""
    await connected(v, A)
    core = await core_link(v)
    cid = await talk(v, A)
    await v.from_device(A, SpeechEnded(conversation_id=cid))
    v.owner.local_stt.on_pause()
    await drain(v)
    assert core.of("voice_pause") == [{"type": "voice_pause"}]
    await v.from_device(A, SpeechStarted(conversation_id=cid))
    v.owner.local_stt.on_pause()
    await v.from_device(A, SpeechEnded(conversation_id=cid))
    await drain(v)
    assert core.of("voice_pause") == [{"type": "voice_pause"}] * 2


async def test_a_decode_never_holds_the_device_messages(gate):
    """Over a real socket: while local STT decodes a frame, the device's next message is still read."""
    v = Voice(FakeDb(), local_stt=FakeStt(), clock=Clock())
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocking(frame, clark_speaking):
        entered.set()
        await release.wait()
        return []

    v.owner.local_stt.feed = blocking
    async with (
        server.listen(v, "127.0.0.1", 0) as srv,
        connect(f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/device/{A}", additional_headers=KEY) as da,
    ):
        await asyncio.wait_for(da.recv(), WAIT)  # its tokens
        cid = await talk(v, A)
        await da.send(BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x01\x00" * 320))
        await asyncio.wait_for(entered.wait(), WAIT)
        await da.send(SpeechStarted(conversation_id=cid).model_dump_json())
        for _ in range(100):
            if v.conv._busy["owner"]:
                break
            await asyncio.sleep(0.01)
        assert v.conv._busy["owner"]  # read while the decode still runs
        release.set()


async def test_a_talk_about_an_alarm_or_a_missed_call_tells_core(v):
    """Core learns what the owner opened the talk about and speaks first. A call that waited does not ring again."""
    await connected(v, A)
    core = await core_link(v)
    alarm = str(uuid.uuid4())
    v.db.tables["messages"] = [{"id": alarm, "label": "critical", "body": "The front door is open"}]
    v.db.tables["calls"] = [{"id": CALL, "origin": "core", "state": "waiting", "reason": "the build\nbroke"}]
    await v.from_device(A, TalkWanted(about=About(kind="critical", id=alarm)))
    cid = v.conv.current[0]
    await v.from_device(A, TalkWanted(about=About(kind="call", id=CALL)))  # the same conversation goes on
    assert v.conv.current == (cid, A)
    first, second = v.db.rows("events", source="talk_about")
    assert first["body"].endswith("The front door is open") and "Speak first" in first["body"]
    assert second["body"].endswith("Your reason: the build broke")
    assert ("call_end_request", {"p_call": CALL}) in v.db.rpcs
    assert len(core.of("voice_call")) == 2  # Core's current run is cut, as when a call is answered


async def test_a_ladder_call_called_back_ends_and_core_is_not_told_twice(v):
    """Its reports are released with it, and the ladder has them spoken in the open conversation."""
    await connected(v, A)
    v.db.tables["calls"] = [{"id": CALL, "origin": "ladder", "state": "waiting", "reason": None}]
    v.db.tables["talk_requests"] = [
        {
            "id": "r1",
            "action": "start",
            "device_id": A,
            "created_at": "a",
            "handled_at": None,
            "about": {"kind": "call", "id": CALL},
        }
    ]
    await v.requests()
    assert v.conv.current[1] == A and v.db.tables["talk_requests"][0]["result"] == "opened"
    assert ("call_end_request", {"p_call": CALL}) in v.db.rpcs and v.db.rows("events") == []


async def test_a_talk_about_something_gone_is_a_plain_talk(v):
    await connected(v, A)
    await v.from_device(A, TalkWanted(about=About(kind="critical", id=str(uuid.uuid4()))))
    assert v.conv.current[1] == A and v.db.rows("events") == []


# --- what the voice keys used (D-FY)


def cloud(monkeypatch, v, stt, tts):
    """Entries of cloud providers, their tokens minted with the key `key-<provider>`."""

    async def mint(entry, kind, store):
        store.served = f"key-{entry.provider}"
        return contracts.EntryToken(token="t", expires_at=T0 + timedelta(minutes=10))

    monkeypatch.setattr(tokens, "mint", mint)
    v.db.tables["settings"][0]["value"] = [{"provider": p} for p in stt]
    v.db.tables["settings"][1]["value"] = [{"provider": p} for p in tts]


async def test_characters_spoken_are_counted_on_elevenlabs_key(v, monkeypatch):
    cloud(monkeypatch, v, ["local"], ["elevenlabs", "local"])
    await connected(v, A)
    await core_link(v)
    cid = await talk(v, A)
    await drain(v)
    await span(v, "Hello.")
    await drain(v)
    assert (
        v.db.rows("key_usage")[0]["amount"] == len("Hello.") and v.db.rows("key_usage")[0]["key_id"] == "key-elevenlabs"
    )
    await v.from_device(A, TtsUsing(conversation_id=cid, index=1))  # local speaks now
    await span(v, "Again.")
    await drain(v)
    assert len(v.db.rows("key_usage")) == 1


async def test_hours_heard_are_counted_on_azures_key(v, monkeypatch):
    cloud(monkeypatch, v, ["elevenlabs", "azure"], ["local"])
    await connected(v, A)
    for provider, hours in (("azure", 0.5), ("elevenlabs", None)):
        v.db.tables["key_usage"] = []
        cid = await talk(v, A)
        await v.from_device(A, Utterance(conversation_id=cid, text="불 켜줘", provider=provider, marks={"final": 310}))
        v.clock.now += timedelta(minutes=30)
        await v.from_device(A, TalkEnded(conversation_id=cid, reason="owner"))
        await drain(v)
        assert [r["amount"] for r in v.db.rows("key_usage")] == ([hours] if hours else [])


async def test_hours_of_a_talk_whose_link_dropped_are_counted_once(v, monkeypatch):
    cloud(monkeypatch, v, ["azure"], ["local"])
    (da,) = await connected(v, A)
    cid = await talk(v, A)
    v.clock.now += timedelta(minutes=6)
    await v.device_gone(A, da)
    await v.from_device(A, TalkEnded(conversation_id=cid, reason="owner"))  # late: it is closed already
    await v.tick()
    await drain(v)
    assert [(r["key_id"], r["amount"]) for r in v.db.rows("key_usage")] == [("key-azure", 0.1)]


async def test_words_heard_by_local_stt_end_the_count_on_azure(v, monkeypatch):
    cloud(monkeypatch, v, ["azure", "local"], ["local"])
    await connected(v, A)
    for text, rows in (("", 1), ("안녕", 0)):  # an empty Final said nothing: Azure still heard the talk
        v.db.tables["key_usage"] = []
        cid = await talk(v, A)
        v.owner.local_stt.events = [Final(text, {"final": 200})]
        await v.device_audio(A, BinaryFrame.pack(BinaryFrame.MIC, 0, b"\x00\x00" * 320))
        v.clock.now += timedelta(minutes=30)
        await v.from_device(A, TalkEnded(conversation_id=cid, reason="owner"))
        await drain(v)
        assert len(v.db.rows("key_usage")) == rows


async def test_a_failed_mint_keeps_the_count_on_the_providers_previous_token(v, monkeypatch):
    cloud(monkeypatch, v, ["local"], ["elevenlabs"])
    await connected(v, A)

    async def fail(entry, kind, store):
        raise keys.NoKey(entry.provider)

    monkeypatch.setattr(tokens, "mint", fail)
    await talk(v, A)
    await drain(v)  # the fresh round at the open fails
    await span(v, "Hello.")
    await drain(v)
    assert [r["key_id"] for r in v.db.rows("key_usage")] == ["key-elevenlabs"]


async def test_a_sentence_said_during_a_token_round_counts_on_the_key_held(v, monkeypatch):
    cloud(monkeypatch, v, ["local"], ["elevenlabs"])
    await connected(v, A)
    mint, entered, release = tokens.mint, asyncio.Event(), asyncio.Event()

    async def slow(entry, kind, store):
        entered.set()
        await release.wait()
        return await mint(entry, kind, store)

    monkeypatch.setattr(tokens, "mint", slow)
    await talk(v, A)
    await asyncio.wait_for(entered.wait(), WAIT)  # the fresh round at the open is in its mint
    await span(v, "Hello.")  # sent while the round is held: its key is chosen now
    release.set()
    await drain(v)
    assert [r["key_id"] for r in v.db.rows("key_usage")] == ["key-elevenlabs"]


async def test_reordered_entries_never_count_on_another_providers_key(v, monkeypatch):
    cloud(monkeypatch, v, ["local"], ["azure", "elevenlabs"])
    await connected(v, A)
    release, mint = asyncio.Event(), tokens.mint

    async def held(entry, kind, store):
        await release.wait()
        return await mint(entry, kind, store)

    monkeypatch.setattr(tokens, "mint", held)
    v.db.tables["settings"][1]["value"] = [{"provider": "elevenlabs"}, {"provider": "azure"}]
    await talk(v, A)  # the talk takes the new order; the round that would mint for it is held
    await span(v, "Hello.")
    release.set()
    await drain(v)
    assert [r["key_id"] for r in v.db.rows("key_usage")] == ["key-elevenlabs"]


async def test_a_sentence_to_a_device_that_is_gone_is_not_counted(v, monkeypatch):
    cloud(monkeypatch, v, ["local"], ["elevenlabs"])
    await connected(v, A)
    await talk(v, A)
    await drain(v)
    del v.links.devices[A]  # its link is gone and the conversation not yet closed
    await span(v, "Hello.")
    await drain(v)
    assert v.db.rows("key_usage") == []


# --- a talk asked for on the watch, heard where the earphones are

W = str(uuid.uuid4())


def with_watch(v, earphones=True):
    v.db.tables["devices"] = [device(W, "watch", "wear"), device(B, "phone", "android", earphones=earphones)]


async def test_a_watch_talk_moves_and_the_watch_can_end_it(v):
    with_watch(v)
    w, b = await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    conversation, on = v.conv.current
    assert on == B and b.of("talk_start") and not w.of("talk_start")
    assert w.of("talk_moved") == [
        {"type": "talk_moved", "conversation_id": conversation, "device_name": "phone", "call_id": None}
    ]
    await v.from_device(W, TalkEnded(conversation_id=conversation, reason="owner"))
    assert v.conv.current is None and len(w.of("talk_end")) == 1 and b.of("talk_end")


async def test_without_a_home_an_old_at_home_keeps_no_watch_talk(v):
    with_watch(v)
    watch, phone = v.db.tables["devices"]
    watch.update(worn=True, at_home=False, capabilities=["location"])
    phone["capabilities"] = ["location"]  # and still at_home from before
    v.db.rows("settings", key="notify.home")[0]["value"] = None
    await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    assert v.conv.current[1] == B


async def test_a_watch_talk_never_moves_to_a_device_voice_cannot_reach(v):
    with_watch(v)
    (w,) = await connected(v, W)
    await v.from_device(W, TalkWanted())
    assert v.conv.current[1] == W and w.of("talk_start") and not w.of("talk_moved")


async def test_a_moved_talk_comes_back_once_when_the_microphone_fails(v):
    with_watch(v)
    w, b = await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    await v.from_device(B, TalkEnded(conversation_id=v.conv.current[0], reason="mic"))
    assert v.conv.current[1] == W and w.of("talk_start") and not w.of("talk_end")
    await v.from_device(W, TalkEnded(conversation_id=v.conv.current[0], reason="mic"))
    assert v.conv.current is None
    await v.from_device(W, TalkWanted())
    assert v.conv.current[1] == W and len(b.of("talk_start")) == 1  # the phone is passed over for now
    await v.from_device(W, TalkEnded(conversation_id=v.conv.current[0], reason="owner"))
    v.clock.now += timedelta(seconds=device_choice.DEAF_SECONDS)
    await v.from_device(W, TalkWanted())
    assert v.conv.current[1] == B


async def test_a_moved_talk_that_cannot_come_back_ends_on_the_watch(v):
    with_watch(v)
    w, _ = await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    cid = v.conv.current[0]
    failing_conversation_insert(v)
    with pytest.raises(OSError):
        await v.from_device(B, TalkEnded(conversation_id=cid, reason="mic"))
    assert v.conv.current is None and [m["conversation_id"] for m in w.of("talk_end")] == [cid]


async def test_a_call_answered_on_the_watch_moves_too(v):
    with_watch(v)
    w, b = await connected(v, W, B)
    core = await core_link(v)
    cid = await answered(v, W)
    assert v.conv.current == (cid, B) and b.of("talk_start")[0]["call_id"] == CALL
    assert w.of("talk_moved")[0]["call_id"] == CALL and core.types()[-1] == "voice_call"
    await v.from_device(W, TalkWanted())  # asked again: the call goes on
    assert v.conv.current == (cid, B)
    await v.from_device(W, CallHangup(call_id=CALL))
    assert v.conv.current is None and w.of("talk_end") and b.of("talk_end")
    assert call_rpcs(v) == [("call_finish", {"p_call": CALL, "p_reason": "owner", "p_result": "answered"})]


async def test_a_moved_call_without_a_microphone_rings_again_and_stays_on_the_watch(v):
    with_watch(v)
    w, _ = await connected(v, W, B)
    cid = await answered(v, W)
    rpc, ended_at_drop = v.db.rpc, []

    async def logged(name, **args):
        if name == "call_drop":
            ended_at_drop.extend(m["conversation_id"] for m in w.of("talk_end"))
        return await rpc(name, **args)

    v.db.rpc = logged
    await v.from_device(B, TalkEnded(conversation_id=cid, reason="mic"))
    assert v.conv.current is None and call_rpcs(v) == [("call_drop", {"p_call": CALL})]
    assert ended_at_drop == [cid] and len(w.of("talk_end")) == 1  # its call screen closes before the new ring
    await v.from_device(W, CallAnswer(call_id=CALL, at=T0))
    assert v.conv.current[1] == W and w.of("talk_start")[0]["call_id"] == CALL


async def test_a_failed_device_choice_drops_the_answered_call(v):
    with_watch(v)
    await connected(v, W, B)

    async def broken():
        raise RuntimeError("database down")

    v.choice.used = broken
    v.db.answers["call_answer"] = True
    await v.from_device(W, CallAnswer(call_id=CALL, at=T0))
    assert v.conv.current is None and call_rpcs(v) == [("call_drop", {"p_call": CALL})]


async def test_asking_again_keeps_the_moved_talk(v):
    """Also when the owner's choice would now be another device, and when the watch's link dropped meanwhile."""
    with_watch(v)
    v.db.tables["devices"].append(device(A, "tablet", "android"))
    w, b, _ = await connected(v, W, B, A)
    await v.from_device(W, TalkWanted())
    current = v.conv.current
    v.db.rows("devices", id=A)[0].update(earphones=True, state_at=(T0 + timedelta(hours=1)).isoformat())
    await v.device_gone(W, w)
    assert v.conv.current == current  # heard on the phone: it goes on without the watch
    (w,) = await connected(v, W)
    assert [m["conversation_id"] for m in w.of("talk_moved")] == [current[0]]  # its screen and its End are back
    await v.from_device(W, TalkWanted())
    assert v.conv.current == current and len(b.of("talk_start")) == 1 and not b.of("talk_end")
    assert len(w.of("talk_moved")) == 2
    await v.from_device(B, TalkWanted())  # the phone asks for the talk it already has: the watch keeps its End
    await v.from_device(W, TalkEnded(conversation_id=current[0], reason="owner"))
    assert v.conv.current is None and w.of("talk_end")


async def test_the_watch_joins_a_talk_already_open_on_the_earphones(v):
    with_watch(v)
    w, b = await connected(v, W, B)
    cid = await talk(v, B)
    assert await talk(v, W) == cid and len(b.of("talk_start")) == 1
    assert w.of("talk_moved")[0]["conversation_id"] == cid


async def test_a_talk_on_the_watch_itself_stays_when_asked_again(v):
    with_watch(v, earphones=False)
    w, b = await connected(v, W, B)
    cid = await answered(v, W)
    v.db.rows("devices", id=B)[0]["earphones"] = True
    await v.from_device(W, TalkWanted())  # moving would hang up the call
    assert v.conv.current == (cid, W) and not b.of("talk_start") and not w.of("talk_moved")


async def test_a_moved_talk_whose_device_goes_ends_on_the_watch(v):
    with_watch(v)
    w, b = await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    cid = v.conv.current[0]
    await v.device_gone(B, b)
    assert v.conv.current is None and v.asker.id is None and w.of("talk_end")[0]["conversation_id"] == cid


async def test_a_watch_that_asked_before_has_no_say_in_the_next_talk(v):
    """A talk elsewhere takes over: the watch's talk ends there, and its late End or a failed microphone changes
    nothing."""
    with_watch(v)
    v.db.tables["devices"].append(device(A, "desk", "windows"))
    w, _, _ = await connected(v, W, B, A)
    await v.from_device(W, TalkWanted())
    old = v.conv.current[0]
    new = await answered(v, A)
    assert v.conv.current == (new, A) and [m["conversation_id"] for m in w.of("talk_end")] == [old]
    await v.from_device(W, TalkEnded(conversation_id=old, reason="owner"))
    await v.from_device(W, TalkEnded(conversation_id=new, reason="owner"))
    assert v.conv.current == (new, A)
    await v.from_device(A, TalkEnded(conversation_id=new, reason="mic"))
    assert v.conv.current is None and not w.of("talk_start") and len(w.of("talk_end")) == 1


async def test_a_second_watch_asking_ends_the_first_ones_screen(v):
    with_watch(v)
    v.db.tables["devices"].append(device(A, "old watch", "wear"))
    w, _, a = await connected(v, W, B, A)
    await v.from_device(A, TalkWanted())
    cid = v.conv.current[0]
    await v.from_device(W, TalkWanted())
    assert v.conv.current[0] == cid and a.of("talk_end") and w.of("talk_moved") and not w.of("talk_end")


async def test_a_moved_talk_counts_on_the_keys_of_the_device_that_hears_and_speaks(v, monkeypatch):
    cloud(monkeypatch, v, ["azure"], ["elevenlabs"])
    with_watch(v)
    await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    await drain(v)
    for id_, name in ((W, "watch"), (B, "phone")):
        v.tokens.served |= {(id_, "stt", "azure"): f"{name}-stt", (id_, "tts", "elevenlabs"): f"{name}-tts"}
    await span(v, "Hello.")
    v.clock.now += timedelta(minutes=30)
    await v.from_device(W, TalkEnded(conversation_id=v.conv.current[0], reason="owner"))
    await drain(v)
    assert {(r["key_id"], r["amount"]) for r in v.db.rows("key_usage")} == {("phone-tts", 6), ("phone-stt", 0.5)}


async def test_a_failed_name_read_never_leaves_the_watch_untold(v):
    with_watch(v)
    w, _ = await connected(v, W, B)
    core = await core_link(v)
    select = v.db.select

    async def no_name(table, **match):
        if table == "devices" and match.get("id") == B:
            raise OSError("database down")
        return await select(table, **match)

    v.db.select = no_name
    await v.from_device(W, TalkWanted())
    cid = v.conv.current[0]
    assert w.of("talk_moved") == [{"type": "talk_moved", "conversation_id": cid, "device_name": "", "call_id": None}]
    assert core.of("voice_state")[-1] == {"type": "voice_state", "open": True, "device_name": None}
    await v.from_device(W, TalkEnded(conversation_id=cid, reason="owner"))
    assert v.conv.current is None


async def test_a_failure_after_the_open_never_leaves_the_watch_untold(v):
    with_watch(v)
    w, _ = await connected(v, W, B)

    async def broken():
        raise RuntimeError("no state")

    v._state = broken
    with pytest.raises(RuntimeError):
        await v.from_device(W, TalkWanted())
    assert v.conv.current[1] == B and w.of("talk_moved")[0]["conversation_id"] == v.conv.current[0]


async def test_a_call_moved_from_a_watch_whose_link_came_back_can_be_hung_up_there(v):
    with_watch(v)
    w, _ = await connected(v, W, B)
    cid = await answered(v, W)
    (new,) = await connected(v, W)  # replaced before the old link was seen dropping
    assert w.closed and [(m["conversation_id"], m["call_id"]) for m in new.of("talk_moved")] == [(cid, CALL)]
    await v.from_device(W, TalkEnded(conversation_id=cid, reason="owner"))
    (later,) = await connected(v, W)
    assert v.conv.current is None and not later.of("talk_moved")  # over: nothing to show


async def test_only_a_watch_without_earphones_has_its_talk_placed(v):
    """A talk that stays where it was asked for never depends on reading every device and conversation."""
    with_watch(v)
    v.db.rows("devices", id=W)[0]["earphones"] = True
    await connected(v, W, B)

    async def broken():
        raise RuntimeError("database down")

    v.choice.used = broken
    for id_ in (B, W):
        await v.from_device(id_, TalkWanted())
        assert v.conv.current[1] == id_


async def test_an_end_pressed_while_the_talk_comes_back_ends_it(v):
    with_watch(v)
    w, _ = await connected(v, W, B)
    await v.from_device(W, TalkWanted())
    old = v.conv.current[0]
    await v.from_device(B, TalkEnded(conversation_id=old, reason="mic"))
    new = v.conv.current[0]
    await v.from_device(B, TalkEnded(conversation_id=old, reason="owner"))  # not from the watch
    await v.from_device(W, TalkEnded(conversation_id=old, reason="error"))  # not the owner's
    assert v.conv.current == (new, W)
    await v.from_device(W, TalkEnded(conversation_id=old, reason="owner"))
    assert v.conv.current is None and w.of("talk_end")[-1]["conversation_id"] == new
    await v.from_device(W, TalkWanted())
    await v.from_device(W, TalkEnded(conversation_id=old, reason="owner"))  # late: the next talk is another one
    assert v.conv.current is not None and v.conv.current[1] == W


async def test_failed_open_leaves_no_unread_failure(v):
    """The database is down at an open: its update raises, and the settings read started beside it fails too. That
    second failure is read, not left for the event loop to report."""
    left = []
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: left.append(context["message"]))

    async def down(*args, **kwargs):
        raise ConnectionError("down")

    v.db.update = v.db.setting = down
    with contextlib.suppress(ConnectionError):  # `pytest.raises` would keep the traceback, and the reads with it
        await v._open(A)
    for _ in range(20):  # the reads end after the open
        await asyncio.sleep(0)
    gc.collect()
    assert left == [] and v.conv.current is None
