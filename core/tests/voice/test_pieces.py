"""The pieces of `Voice` alone, each with only what it is given."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.protocol.contracts import Heard
from clark.protocol.voice_link import CoreSpan, VoiceCut, VoicePause
from clark.voice.asker import Asker
from clark.voice.calls import CallRows
from clark.voice.clark_speech import ClarkSpeech
from clark.voice.conversation import Conversations
from clark.voice.conversation_rows import ConversationRows
from clark.voice.entries_in_use import EntriesInUse
from clark.voice.links import Links
from clark.voice.local_stt import Onset
from clark.voice.owner_speech import OwnerSpeech
from clark.voice.providers import VoiceEntry
from clark.voice.turns import Turns


class Db:
    """Records the writes; `down` makes them raise."""

    def __init__(self):
        self.writes: list[tuple] = []
        self.down = False

    async def update(self, table, values, **match):
        if self.down:
            raise ConnectionError("down")
        self.writes.append((table, values, match))

    async def insert(self, table, row):
        await self.update(table, row)


async def core() -> str:
    return "core"


async def test_failed_close_is_kept_and_closed_before_the_next_open():
    db = Db()
    rows = ConversationRows(db, core)
    db.down = True
    await rows.close("c1", "silence")
    assert rows.unclosed == [("c1", "silence")]
    with pytest.raises(ConnectionError):
        await rows.retry()
    with pytest.raises(ConnectionError):
        await rows.close_left_open()
    assert rows.unclosed == [("c1", "silence")]
    db.down = False
    await rows.close_left_open()
    assert rows.unclosed == [] and db.writes == [
        ("conversations", {"closed_at": "now", "close_reason": "silence"}, {"is_null": ("closed_at",)})
    ]


async def test_opened_by_is_written_once_at_its_report():
    db = Db()
    rows = ConversationRows(db, core)
    await rows.insert("c1", "d", None, "m1")
    db.writes.clear()
    await rows.report_exists("m2")
    assert db.writes == []
    await rows.report_exists("m1")
    await rows.report_exists("m1")
    assert db.writes == [("conversations", {"opened_by": "m1"}, {"id": "c1"})]


async def test_unended_call_is_retried_and_never_rings_again():
    class Calls(Db):
        async def rpc(self, name, **args):
            await self.update(name, args)

        async def select(self, table, **match):
            return [{"id": "hung-up"}, {"id": "open"}, {"id": "stray"}]

    db = Calls()
    calls = CallRows(db, core)
    db.down = True
    await calls.end("hung-up", "owner")
    db.down = False
    await calls.drop_strays("open")
    assert db.writes == [("call_drop", {"p_call": "stray"}, {})]
    await calls.finish()
    assert db.writes[1:] == [
        ("call_finish", {"p_call": "hung-up", "p_reason": "owner", "p_result": "answered"}, {}),
    ]
    assert not calls.unended


async def test_entries_follow_the_device_and_find_the_billed_key():
    noted, db = [], Db()
    now = datetime(2026, 12, 29, tzinfo=UTC)

    served = {("d", "stt", "azure"): "k-az", ("d", "tts", "elevenlabs"): "k-el"}
    clock = {"now": now}
    entries = EntriesInUse(db, lambda: clock["now"], served, lambda coro, what: noted.append(coro))
    assert entries.local_voice is None and entries.speech_key("d") is None  # no conversation yet
    entries.open(
        [VoiceEntry(provider="azure"), VoiceEntry(provider="local")],
        [VoiceEntry(provider="local", voice="M1"), VoiceEntry(provider="elevenlabs")],
    )
    assert entries.local_voice == "M1" and entries.speech_key("d") is None
    entries.speaking_with(5)  # no such entry
    assert entries.local_voice == "M1"
    entries.speaking_with(1)
    assert entries.local_voice is None and entries.speech_key("d") == "k-el" and entries.speech_key("e") is None
    clock["now"] += timedelta(minutes=30)
    entries.count_hearing("d")
    entries.heard_by = "local"  # the last words were heard here: nothing is billed
    entries.count_hearing("d")
    (note,) = noted
    await note
    assert db.writes == [("key_usage", {"key_id": "k-az", "amount": 0.5, "model": None}, {})]


async def test_a_cut_keeps_what_was_heard_and_a_close_marks_the_rest():
    db, conv = Db(), Conversations()
    sent = []

    async def to(*message):
        sent.append(message)

    def clock():
        return datetime(2026, 12, 29, tzinfo=UTC)

    speech = ClarkSpeech(db, conv, clock, Turns(db, clock, lambda c, w: c.close()), None, to_device=to, to_core=to)
    conv.open("d", clock(), "c1")
    speech.open(to)
    cut, rest, refused = (str(uuid.uuid4()) for _ in range(3))
    speech.start(cut, None)
    await speech.piece(CoreSpan(message_id=cut, reply_to=None, text="One. Two.", start=True, end=True), None)
    speech.heard(Heard(message_id=cut, seq=0, chars=None, first_sound_ms=None, settled=True))
    assert speech.sounding() == {cut}
    await speech.cut_in()
    assert not speech.speaking() and sent[-1] == (VoiceCut(message_id=cut, heard=len("One.")),)
    speech.start(rest, None)
    await speech.piece(CoreSpan(message_id=rest, reply_to=None, text="Three.", start=True, end=True), None)
    db.down = True
    speech.refused.add(refused)
    await speech.piece(CoreSpan(message_id=refused, reply_to=None, text="No.", start=True, end=True), None)
    speech.close()
    assert speech.unmarked == {rest, refused} and not speech.refused and not speech.spans
    db.down = False
    await speech.mark()
    assert not speech.unmarked and {w[2]["message_id"] for w in db.writes} == {rest, refused}


async def test_a_reset_drops_a_running_feed_and_a_pause_is_told_once():
    class Stt:
        def __init__(self):
            self.go, self.resets = asyncio.Event(), 0

        def reset(self):
            self.resets += 1

        async def feed(self, pcm, clark_speaking):
            await self.go.wait()
            return [Onset(), Onset()]

    def clock():
        return datetime(2026, 12, 29, tzinfo=UTC)

    async def to_core(message):
        told.append(message)

    async def heard():
        got = []

        async def hear(event):
            got.append(event)

        await owner.listen(b"", lambda: False, hear)
        return got

    told, tasks = [], []
    conv, stt = Conversations(), Stt()
    owner = OwnerSpeech(
        Db(),
        conv,
        clock,
        Turns(Db(), clock, lambda c, w: c.close()),
        stt,
        core=core,
        to_core=to_core,
        spawn=lambda coro, what: tasks.append(asyncio.create_task(coro)),
    )
    stt.on_pause()  # no conversation: nobody to tell
    conv.open("d", clock(), "c1")
    running = [asyncio.create_task(heard()) for _ in range(2)]
    await asyncio.sleep(0)
    owner.reset()
    stt.go.set()
    assert await asyncio.gather(*running) == [[], []] and stt.resets == 1
    assert await heard() == [Onset(), Onset()]
    stt.on_pause()
    owner.pause()
    owner.speaking(True)
    owner.pause()
    await asyncio.gather(*tasks)
    assert told == [VoicePause(), VoicePause()]


async def test_only_the_last_watch_that_asked_shows_the_talk():
    class Names(Db):
        async def select(self, table, **match):
            if self.down:
                raise ConnectionError("down")
            return [{"name": "phone"}]

    class Ws:
        def __init__(self):
            self.sent = []

        async def send(self, data):
            m = json.loads(data)
            self.sent.append((m["type"], m.get("device_name")))

    db = Names()
    links = Links(db)
    w1, w2 = links.devices["w1"], links.devices["w2"] = Ws(), Ws()
    asker, talk = Asker(links), (str(uuid.uuid4()), "w1")
    await asker.tell("w1", talk, None)  # heard on the watch itself
    assert asker.id is None and w1.sent == []
    talk = (talk[0], "p")
    await asker.tell("w1", talk, None)
    db.down = True  # a name not read leaves the screen without one
    await asker.tell("w2", talk, None)
    await asker.end(talk[0])
    await asker.end(talk[0])
    assert w1.sent == [("talk_moved", "phone"), ("talk_end", None)]
    assert w2.sent == [("talk_moved", ""), ("talk_end", None)]
