"""DeviceVoice with fake providers, a fake microphone, player and VAD, and recorded PCM
(clients/windows/tests/device/fixtures)."""

import asyncio
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pytest

from clark.device import audio_io, cloud, pre_listen, vad
from clark.device import voice as device_voice
from clark.device.cloud import Chunk, ProviderError
from clark.device.voice import DeviceVoice
from clark.protocol.contracts import (
    BinaryFrame,
    CutIn,
    EntryToken,
    Heard,
    Positions,
    ProviderEntry,
    ProviderFailed,
    Say,
    SayLocal,
    SpeechEnded,
    SpeechStarted,
    Stop,
    TalkEnd,
    TalkEnded,
    TalkStart,
    Tokens,
    TokensWanted,
    TtsUsing,
    Utterance,
)
from clark.protocol.device import LOCAL_PAUSE_MS, TOKEN_MARGIN_SECONDS, UTTERANCE_KEEP_MS

SPEECH = (Path(__file__).parent / "fixtures" / "speech-ko-16k.pcm").read_bytes()  # Supertonic, "불 좀 켜 줘."
FRAME = 640  # 20 ms of 16 kHz s16le
SILENCE = bytes(FRAME)
LOUD = b"\x00\x10" * (FRAME // 2)
CONV = uuid.uuid4()
MSG = uuid.uuid4()
WAIT = 5  # test-only bound on a thread handshake
STT0, TTS0 = Positions(stt=[0], tts=[]), Positions(stt=[], tts=[0])  # what an answer answers


def frames(pcm: bytes) -> list[bytes]:
    return [pcm[i : i + FRAME] for i in range(0, len(pcm) - FRAME + 1, FRAME)]


def token(name: str, minutes: int = 10, region: str = "koreacentral") -> EntryToken:
    return EntryToken(token=name, expires_at=datetime.now(UTC) + timedelta(minutes=minutes), region=region)


class FakeMic:
    def __init__(self):
        self.on_frame = self.on_lost = None
        self.running = False
        self.starts = 0

    def start(self, on_frame, on_lost):
        self.on_frame, self.on_lost, self.running = on_frame, on_lost, True
        self.starts += 1

    def stop(self):
        self.running = False


class FakePlayer:
    def __init__(self):
        self.on_position = None
        self.added: list[tuple[int, int, bytes]] = []
        self.clears = 0

    def add(self, seq, rate, pcm):
        self.added.append((seq, rate, pcm))

    def clear(self):
        self.clears += 1
        self.added = []

    def stop(self):
        self.clear()


class FakeVad:
    """Speech when any sample is not zero: the fixture's half second of silence around the words is zeros."""

    def speech(self, pcm: bytes) -> bool:
        return any(pcm)

    def reset(self):
        pass


class FakeStt:
    instances: ClassVar[list["FakeStt"]] = []
    refuse: ClassVar[set[str]] = set()
    fail_start: ClassVar[dict[str, ProviderError]] = {}  # provider -> the error its start raises
    hang: ClassVar[bool] = False  # its start connects for ever

    def __init__(self, entry, on_partial, on_final, on_failed):
        self.entry, self.on_partial, self.on_final, self.on_failed = entry, on_partial, on_final, on_failed
        self.name = entry.provider
        self.single_use = entry.provider == "elevenlabs"
        self.token = None
        self.fed: list[bytes] = []
        self.closed = False
        FakeStt.instances.append(self)

    async def start(self, token):
        if token and token.token in FakeStt.refuse:
            raise ProviderError("handshake 401", refused=True)
        if FakeStt.hang:
            await asyncio.Event().wait()
        if self.name in FakeStt.fail_start:
            raise FakeStt.fail_start[self.name]
        self.token, self.region = token and token.token, token and token.region

    def feed(self, pcm):
        self.fed.append(pcm)

    def renew(self, token):
        self.token = token.token

    async def close(self):
        self.closed = True


class FakeTts:
    instances: ClassVar[list["FakeTts"]] = []
    fail: ClassVar[set[str]] = set()  # providers whose say fails (quota)
    fail_after: ClassVar[set[str]] = set()  # providers whose say fails after 0.2 s of audio (3 characters)
    error: ClassVar[ProviderError] = ProviderError("quota_exceeded")
    asleep: ClassVar[int] = 0  # so many of the next `say` calls find the socket closed by the provider's idle limit
    hold: ClassVar[asyncio.Event | None] = None  # when set: a sentence's audio is all there, its end comes later

    def __init__(self, entry):
        self.entry = entry
        self.name = entry.provider
        self.single_use = entry.provider == "elevenlabs"
        self.token = None
        self.said: list[tuple[int, str]] = []
        FakeTts.instances.append(self)

    async def start(self, token):
        self.token, self.region = token and token.token, token and token.region

    def renew(self, token):
        self.token = token.token

    async def say(self, seq, text):
        if FakeTts.asleep:
            FakeTts.asleep -= 1
            raise ProviderError("closed", idle=True)
        self.said.append((seq, text))
        if self.name in FakeTts.fail:
            raise FakeTts.error
        if self.name in FakeTts.fail_after:
            yield Chunk(LOUD * 10, [(200, 3)])
            raise FakeTts.error
        # 0.5 s of audio; the first 3 characters heard at 200 ms, all 6 at 500 ms
        yield Chunk(LOUD * 25, [(200, 3), (500, 6)])
        if FakeTts.hold is not None:
            await FakeTts.hold.wait()

    def cancel(self):
        pass

    async def close(self):
        pass


@pytest.fixture
def rig(monkeypatch):
    FakeStt.instances, FakeTts.instances, FakeStt.refuse, FakeTts.fail = [], [], set(), set()
    FakeStt.fail_start, FakeStt.hang, FakeTts.asleep = {}, False, 0
    FakeTts.error, FakeTts.hold, FakeTts.fail_after = ProviderError("quota_exceeded"), None, set()
    sent: list = []
    ear = {"on": False}
    mic, player = FakeMic(), FakePlayer()

    def send(message) -> bool:  # the link is up: queued
        sent.append(message)
        return True

    voice = DeviceVoice(
        send,
        lambda: ear["on"],
        mic=mic,
        player=player,
        vad=FakeVad(),
        stt={"elevenlabs": FakeStt, "azure": FakeStt, "system": FakeStt},
        tts={"elevenlabs": FakeTts, "azure": FakeTts, "system": FakeTts},
    )
    return voice, sent, mic, player, ear


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


async def until(condition) -> None:
    """For work on real threads (the Azure client's SDK calls)."""
    for _ in range(WAIT * 100):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def entries(*providers: str) -> list[ProviderEntry]:
    return [ProviderEntry(provider=p) for p in providers]


async def start(voice, stt=("elevenlabs", "azure"), tts=("elevenlabs",), stt_tokens=None, tts_tokens=None):
    stt_tokens = stt_tokens or [None if p == "local" else token(f"stt-{p}") for p in stt]
    tts_tokens = tts_tokens or [None if p == "local" else token(f"tts-{p}") for p in tts]
    voice.handle(Tokens(stt=stt_tokens, tts=tts_tokens))
    voice.handle(TalkStart(conversation_id=CONV, stt=entries(*stt), tts=entries(*tts)))
    await settle()


def of(sent, kind):
    return [m for m in sent if isinstance(m, kind)]


async def test_talk_start_opens_first_provider(rig):
    voice, sent, mic, _, _ = rig
    # the first STT entry has no token (no key stored): skipped for the next at once
    await start(voice, stt=("elevenlabs", "azure"), tts=("azure", "elevenlabs"), stt_tokens=[None, token("stt-azure")])
    assert mic.running and FakeStt.instances == []
    assert of(sent, TokensWanted) == [TokensWanted(stt=[0], tts=[])]  # asked at the talk's start (D-CX)
    voice.handle(Tokens(stt=[None, None], tts=[None, None], answers=STT0))  # none came (no key stored): the next entry
    await settle()
    assert [(s.name, s.token) for s in FakeStt.instances] == [("azure", "stt-azure")]
    assert [(t.name, t.token) for t in FakeTts.instances] == [("azure", "tts-azure")]
    assert len(of(sent, TokensWanted)) == 1  # an Azure token is not single-use

    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    assert not mic.running and FakeStt.instances[0].closed


async def test_system_entry_starts_without_token(rig):
    voice, sent, mic, _, _ = rig
    await start(voice, stt=("system",), tts=("system",), stt_tokens=[None], tts_tokens=[None])
    assert [(s.name, s.token) for s in FakeStt.instances] == [("system", None)]  # started with no token
    assert [(t.name, t.token) for t in FakeTts.instances] == [("system", None)]
    assert of(sent, TokensWanted) == []  # none asked for
    assert mic.running
    FakeStt.instances[0].on_final("불 좀 켜 줘.")
    await settle()
    assert [(u.text, u.provider) for u in of(sent, Utterance)] == [("불 좀 켜 줘.", "system")]


async def test_single_use_token_is_replaced(rig):
    voice, sent, _, _, _ = rig
    await start(voice, stt=("elevenlabs",), tts=("elevenlabs",))
    assert [(s.name, s.token) for s in FakeStt.instances] == [("elevenlabs", "stt-elevenlabs")]
    wanted = of(sent, TokensWanted)
    assert sorted((tuple(w.stt), tuple(w.tts)) for w in wanted) == [((), (0,)), ((0,), ())]


async def test_stt_fallback_replays_utterance(rig):
    voice, sent, mic, _, _ = rig
    await start(voice, stt=("elevenlabs", "azure"))
    first = FakeStt.instances[0]
    speech = frames(SPEECH)
    for f in speech[:60]:  # 0.5 s of silence, then 0.7 s of the words
        mic.on_frame(f)
    onset = next(i for i, f in enumerate(speech) if any(f))
    first.on_failed(ProviderError("quota_exceeded", refused=True))
    await settle()
    second = FakeStt.instances[1]
    assert second.name == "azure" and second.token == "stt-azure"
    for f in speech[60:]:
        mic.on_frame(f)
    # the utterance since its onset, then everything after the failure: nothing the owner said is lost
    assert b"".join(speech[onset:]) in b"".join(second.fed)
    assert TokensWanted(stt=[0], tts=[]) in sent
    second.on_final("불 좀 켜 줘.")
    first.on_final("불 좀")  # a late event of the failed provider is not the owner's words
    await settle()
    utterances = of(sent, Utterance)
    assert [(u.text, u.provider) for u in utterances] == [("불 좀 켜 줘.", "azure")]
    assert "final" in utterances[0].marks


async def test_no_stt_left_ends_talk(rig):
    voice, sent, mic, _, _ = rig
    await start(voice, stt=("elevenlabs",))
    FakeStt.instances[0].on_failed(ProviderError("closed"))
    await settle()
    assert of(sent, TalkEnded) == [TalkEnded(conversation_id=CONV, reason="error")]
    assert not mic.running


async def say(voice, seq=0, text="불 좀 켜 줘"):
    voice.handle(Say(seq=seq, message_id=MSG, text=text))
    await settle()


async def test_earphone_onset_pauses_and_resumes(rig):
    voice, sent, mic, player, ear = rig
    ear["on"] = True
    await start(voice)
    await say(voice)
    assert [(s, r) for s, r, _ in player.added] == [(0, 16000)]
    mic.on_frame(LOUD)  # a cough
    assert player.clears == 1 and player.added == []
    for _ in range(LOCAL_PAUSE_MS // 20):
        mic.on_frame(SILENCE)
    # no word came: the sentence plays again from its start
    assert [(s, r, len(p)) for s, r, p in player.added] == [(0, 16000, len(LOUD) * 25)]
    assert of(sent, CutIn) == []


async def test_tts_fallback_says_the_sentence_again(rig):
    voice, sent, _, player, _ = rig
    FakeTts.fail = {"elevenlabs"}
    await start(voice, tts=("elevenlabs", "azure"))
    await say(voice, text="ok")
    assert [(t.name, t.said) for t in FakeTts.instances] == [("elevenlabs", [(0, "ok")]), ("azure", [(0, "ok")])]
    assert [(s, len(p)) for s, _, p in player.added] == [(0, len(LOUD) * 25)]
    assert TokensWanted(stt=[], tts=[0]) in sent


async def test_no_same_entry_retry(rig):
    """A failing entry is not tried again, even for a failure worth it: the next entry starts."""
    voice, sent, _, _, _ = rig
    await start(voice, stt=("azure", "elevenlabs"))
    FakeStt.instances[0].on_failed(ProviderError("canceled ServiceTimeout"))
    await settle()
    assert [s.name for s in FakeStt.instances] == ["azure", "elevenlabs"]
    assert of(sent, TalkEnded) == []
    assert TokensWanted(stt=[0], tts=[]) not in sent  # Azure's token was not refused


async def test_failed_start_closes_provider(rig):
    voice, _, _, _, _ = rig
    FakeStt.fail_start = {"azure": ProviderError("canceled ConnectionFailure")}
    await start(voice, stt=("azure", "elevenlabs"))
    assert [(s.name, s.closed) for s in FakeStt.instances] == [("azure", True), ("elevenlabs", False)]


async def test_provider_failure_reported(rig):
    """A new problem goes to `voice` (which tells Core); the same one again in the run sends nothing (D-R)."""
    voice, sent, _, _, _ = rig
    FakeStt.fail_start = {"azure": ProviderError("quota_exceeded")}
    await start(voice, stt=("azure", "elevenlabs"))
    assert of(sent, ProviderFailed) == [ProviderFailed(kind="stt", index=0, why="quota_exceeded")]
    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    await start(voice, stt=("azure", "elevenlabs"))  # the next conversation: the same failure, the same run
    assert len(FakeStt.instances) == 4 and len(of(sent, ProviderFailed)) == 1


async def test_stale_token_asked_at_talk_start(rig):
    """A token within TOKEN_MARGIN_SECONDS of expiry at `TalkStart` is asked for; STT starts on the answer, and the
    words spoken meanwhile reach it (D-CX)."""
    voice, sent, mic, _, _ = rig
    voice.handle(Tokens(stt=[token("old", minutes=0.5)], tts=[None]))
    voice.handle(TalkStart(conversation_id=CONV, stt=entries("azure"), tts=entries("local")))
    await settle()
    assert of(sent, TokensWanted) == [TokensWanted(stt=[0], tts=[])] and FakeStt.instances == []
    speech = frames(SPEECH)
    for f in speech[:60]:
        mic.on_frame(f)
    onset = next(i for i, f in enumerate(speech) if any(f))
    voice.handle(Tokens(stt=[token("new")], tts=[None], answers=STT0))
    await settle()
    (stt,) = FakeStt.instances
    assert stt.token == "new" and b"".join(speech[onset:60]) in b"".join(stt.fed)
    assert of(sent, TalkEnded) == []


async def test_answers_in_any_order_match_exactly(rig):
    """STT and TTS asked at once at `TalkStart`; the TTS entry's None answer (no key stored) comes back first. It
    answers only the TTS position: the conversation goes on, STT starts on its own answer, and held tokens stay."""
    voice, sent, _, _, _ = rig
    voice.handle(Tokens(stt=[token("old", minutes=0.5), token("s1")], tts=[None]))
    voice.handle(TalkStart(conversation_id=CONV, stt=entries("azure", "azure"), tts=entries("elevenlabs")))
    await settle()
    assert sorted((tuple(w.stt), tuple(w.tts)) for w in of(sent, TokensWanted)) == [((), (0,)), ((0,), ())]
    voice.handle(Tokens(stt=[None, None], tts=[None], answers=TTS0))
    await settle()
    assert FakeStt.instances == [] and of(sent, TalkEnded) == []  # STT still waits for its own answer
    assert [t and t.token for t in voice.tokens.held["stt"]] == ["old", "s1"]
    voice.handle(Tokens(stt=[token("new"), None], tts=[None], answers=STT0))
    await settle()
    assert [(s.name, s.token) for s in FakeStt.instances] == [("azure", "new")]
    assert [t and t.token for t in voice.tokens.held["stt"]] == ["new", "s1"] and voice.tokens.pending == []
    assert of(sent, TalkEnded) == []


async def test_refresh_before_expiry(rig):
    voice, sent, _, _, _ = rig
    now = {"t": 1_000_000.0}
    voice.tokens.wall = lambda: now["t"]
    expires = datetime.fromtimestamp(now["t"] + TOKEN_MARGIN_SECONDS + 0.05, UTC)
    voice.handle(Tokens(stt=[EntryToken(token="a", expires_at=expires)], tts=[]))
    task = asyncio.create_task(voice.refresh())
    try:
        await settle()
        assert of(sent, TokensWanted) == []
        now["t"] += 0.05  # expires_at - TOKEN_MARGIN_SECONDS
        await until(lambda: of(sent, TokensWanted))
        await asyncio.sleep(0.1)
        assert of(sent, TokensWanted) == [TokensWanted(stt=[0], tts=[])]  # once: it is pending now
    finally:
        task.cancel()


async def test_azure_token_renewed_in_place(rig):
    voice, _, _, _, _ = rig
    await start(voice, stt=("azure",), tts=("azure",))
    voice.handle(Tokens(stt=[token("stt-new")], tts=[token("tts-new")]))
    assert (FakeStt.instances[0].token, FakeTts.instances[0].token) == ("stt-new", "tts-new")


async def test_azure_refresh_for_another_region_ends_the_stream(rig):
    """A stream cannot change its region: its token for another one ends it (the provider-failure path), the same
    region only renews it in place."""
    voice, sent, _, _, _ = rig
    await start(voice, stt=("azure", "elevenlabs"), tts=("azure", "elevenlabs"))
    voice.handle(Tokens(stt=[token("stt-same"), token("e")], tts=[token("tts-same"), token("e")]))
    assert (FakeStt.instances[0].token, FakeTts.instances[0].token) == ("stt-same", "tts-same")
    assert voice.stt is FakeStt.instances[0] and voice.tts is FakeTts.instances[0]
    voice.handle(
        Tokens(stt=[token("stt-far", region="eastus"), token("e")], tts=[token("tts-far", region="eastus"), token("e")])
    )
    await until(lambda: voice.stt is not FakeStt.instances[0] and voice.tts is not FakeTts.instances[0])
    assert (FakeStt.instances[0].token, FakeTts.instances[0].token) == ("stt-same", "tts-same")  # never renewed
    assert FakeStt.instances[0].closed
    assert [(m.kind, m.index, m.why) for m in of(sent, ProviderFailed)] == [
        ("stt", 0, "region_changed"),
        ("tts", 0, "region_changed"),
    ]


async def test_earphone_pause_then_word(rig):
    voice, sent, mic, player, ear = rig
    ear["on"] = True
    await start(voice)
    await say(voice)
    mic.on_frame(LOUD)  # paused
    assert player.clears == 1 and player.added == []
    FakeStt.instances[0].on_partial("잠깐")
    assert of(sent, CutIn) == [CutIn(conversation_id=CONV)]
    await say(voice, seq=1, text="네")
    assert [s for s, _, _ in player.added] == [1]


class _Done:
    """An SDK future: `get` runs `then` on the calling (worker) thread."""

    def __init__(self, then=None):
        self.then = then

    def get(self):
        if self.then is not None:
            self.then()


async def test_azure_failure_ends_queued_sentences(rig):
    """Two sentences on one AzureTts, the first fails: the second, queued on it, is said by the next entry, and no
    settled Heard comes for it before that (D-I1)."""
    voice, sent, _, player, _ = rig
    started = threading.Event()

    class Synth:
        def start_speaking_text_async(self, text):
            return _Done(started.set if text == "one" else None)

        def stop_speaking_async(self):
            return _Done()  # a stop's own cancel is CancelledByUser: no event of ours

    class Azure(cloud.AzureTts):
        async def start(self, token):
            self._loop, self._synth, self.region = asyncio.get_running_loop(), Synth(), token.region

    voice.tts_classes = {"azure": Azure, "elevenlabs": FakeTts}
    await start(voice, tts=("azure", "elevenlabs"))
    await say(voice, 0, "one")
    await say(voice, 1, "two")
    await asyncio.to_thread(started.wait, WAIT)
    voice.tts._put(ProviderError("canceled TooManyRequests"))
    await until(lambda: FakeTts.instances and len(FakeTts.instances[0].said) == 2)
    assert FakeTts.instances[0].said == [(0, "one"), (1, "two")]
    assert [h for h in of(sent, Heard) if h.seq == 1] == []
    player.on_position(0, 8000, True)
    player.on_position(1, 8000, True)
    assert [(h.seq, h.chars, h.tts) for h in of(sent, Heard) if h.settled] == [
        (0, None, "elevenlabs"),
        (1, None, "elevenlabs"),
    ]


async def test_failing_tts_does_not_loop_one_sentence(rig):
    voice, _, _, player, _ = rig
    FakeTts.fail, FakeTts.error = {"azure"}, ProviderError("canceled ConnectionFailure")
    await start(voice, tts=("azure",))
    await say(voice)
    assert [len(t.said) for t in FakeTts.instances] == [1]  # tried, then no entry is left
    assert player.added == [] and voice.playback.sentences == {}


async def test_heard_done_when_the_sentence_ends_after_its_audio_played(rig):
    voice, sent, _, player, _ = rig
    FakeTts.hold = asyncio.Event()
    await start(voice)
    await say(voice)
    player.on_position(0, 8000, True)  # all of its audio played; the provider has not ended the sentence yet
    assert [h.chars is None for h in of(sent, Heard)] == [False]
    FakeTts.hold.set()
    await settle()
    assert [h.chars for h in of(sent, Heard)] == [6, None]
    assert voice.playback.sentences == {}
    FakeStt.instances[0].on_partial("잠깐")  # nothing is playing: no cut
    assert of(sent, CutIn) == []


async def test_a_sentence_cut_short_by_a_failure_is_never_done(rig):
    voice, sent, _, player, _ = rig
    FakeTts.fail_after = {"elevenlabs"}
    await start(voice, tts=("elevenlabs", "azure"))
    await say(voice)
    assert [t.said for t in FakeTts.instances] == [[(0, "불 좀 켜 줘")], []]  # its audio began: not said again
    player.on_position(0, 3200, True)  # all of the part that came played
    last = of(sent, Heard)[-1]
    assert (last.chars, last.settled) == (3, True)  # the part heard, not None
    assert voice.playback.sentences == {}


async def test_a_partly_played_sentence_completes_when_its_provider_fails_on_another(rig):
    """The second sentence fails while the first is partly played: the closed provider may never end the first, so
    the failure completes it (the part that came), and the second goes to the next entry."""
    voice, sent, _, player, _ = rig
    never = asyncio.Event()

    class Stalling(FakeTts):
        async def say(self, seq, text):
            self.said.append((seq, text))
            if seq == 1:
                raise ProviderError("closed")
            yield Chunk(LOUD * 10, [(200, 3)])
            await never.wait()  # closed: it never ends this sentence

    voice.tts_classes = {"elevenlabs": Stalling, "azure": FakeTts}
    await start(voice, tts=("elevenlabs", "azure"))
    await say(voice, 0, "one")
    await say(voice, 1, "two")
    assert FakeTts.instances[1].said == [(1, "two")]
    player.on_position(0, 3200, True)
    player.on_position(1, 8000, True)
    assert [(h.seq, h.chars) for h in of(sent, Heard) if h.settled] == [(0, 3), (1, None)]


async def test_tts_entry_in_use_and_a_dropped_sentence(rig):
    """The device tells `voice` the TTS entry it speaks with; a sentence it cannot say (it fell back to `local`, whose
    audio only `voice` makes) is dropped with a settled Heard, so `voice` never waits for it."""
    voice, sent, _, player, _ = rig
    FakeTts.fail = {"elevenlabs"}
    await start(voice, tts=("elevenlabs", "local"))
    assert of(sent, TtsUsing) == [TtsUsing(conversation_id=CONV, index=0)]
    await say(voice)
    assert of(sent, TtsUsing) == [TtsUsing(conversation_id=CONV, index=0), TtsUsing(conversation_id=CONV, index=1)]
    assert of(sent, Heard) == [Heard(message_id=MSG, seq=0, chars=0, first_sound_ms=None, settled=True)]
    assert player.added == [] and voice.playback.sentences == {}


async def test_token_answers_change_only_what_they_answer(rig):
    voice, _, _, _, _ = rig
    voice.handle(Tokens(stt=[token("s0"), token("s1")], tts=[token("t0")]))
    voice.tokens.drop("stt", 0)
    voice.tokens.drop("tts", 0)  # two requests in flight
    # the answer to the STT request: the other positions are None and stay as they were
    voice.handle(Tokens(stt=[token("s0b"), None], tts=[None], answers=STT0))
    assert [t and t.token for t in voice.tokens.held["stt"]] == ["s0b", "s1"]
    assert voice.tokens.held["tts"] == [None] and ("tts", 0) in voice.tokens.pending
    voice.handle(Tokens(stt=[None, None], tts=[None], answers=TTS0))  # the TTS request failed: it stays empty
    assert [t and t.token for t in voice.tokens.held["stt"]] == ["s0b", "s1"] and not voice.tokens.pending
    voice.handle(Tokens(stt=[token("s0c"), None], tts=[token("t0c")]))  # a full round: None clears
    assert [t and t.token for t in voice.tokens.held["stt"]] == ["s0c", None]
    assert [t and t.token for t in voice.tokens.held["tts"]] == ["t0c"]


async def test_token_wanted_while_offline_is_asked_for_again(rig):
    voice, sent, _, _, _ = rig
    up = voice.tokens.send
    voice.tokens.send = lambda message: False  # the link is down: nothing is queued, so nothing is pending
    await start(voice, stt=("elevenlabs", "azure"))
    assert voice.tokens.pending == []
    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    voice.tokens.send = up
    await start(voice, stt=("elevenlabs", "azure"))  # the connect's full round, then a talk spends the tokens again
    assert TokensWanted(stt=[0], tts=[]) in sent and TokensWanted(stt=[], tts=[0]) in sent


async def test_replay_is_fed_in_order_before_live_frames(rig):
    voice, _, mic, _, _ = rig
    await start(voice, stt=("elevenlabs", "azure"))
    speech = frames(SPEECH)
    for f in speech[:60]:
        mic.on_frame(f)
    FakeStt.instances[0].on_failed(ProviderError("quota_exceeded"))
    mic.on_frame(speech[60])  # arrives while the next provider connects
    await settle()
    mic.on_frame(speech[61])
    fed = b"".join(FakeStt.instances[1].fed)
    assert fed.endswith(speech[60] + speech[61]) and fed.count(speech[60]) == 1


async def test_onset_and_end_of_speech_go_to_voice(rig):
    """Every onset, with Clark quiet too, and its end after LOCAL_PAUSE_MS of silence: `voice` stops its silence clock
    while the owner speaks (cloud STT gives it no other sign)."""
    voice, sent, mic, _, _ = rig
    await start(voice)
    mic.on_frame(LOUD)
    mic.on_frame(LOUD)
    assert of(sent, SpeechStarted) == [SpeechStarted(conversation_id=CONV)] and of(sent, SpeechEnded) == []
    for _ in range(LOCAL_PAUSE_MS // 20):
        mic.on_frame(SILENCE)
    assert of(sent, SpeechEnded) == [SpeechEnded(conversation_id=CONV)]


async def test_speaker_onset_does_not_pause(rig):
    voice, _, mic, player, _ = rig
    await start(voice)
    await say(voice)
    mic.on_frame(LOUD)
    assert player.clears == 0


async def test_word_while_speaking_cuts_in(rig):
    voice, sent, _, player, _ = rig
    await start(voice)
    await say(voice)
    stt = FakeStt.instances[0]
    stt.on_partial("...")  # no word: echo or noise cuts nothing
    assert of(sent, CutIn) == []
    stt.on_partial("잠깐")
    assert of(sent, CutIn) == [CutIn(conversation_id=CONV)]
    assert player.clears == 1
    stt.on_partial("잠깐만")  # once per cut
    assert len(of(sent, CutIn)) == 1


async def test_stop_from_voice_stops_playback(rig):
    voice, sent, _, player, _ = rig
    await start(voice, stt=("local",))
    await say(voice)
    voice.handle(Stop())
    assert player.clears == 1
    assert of(sent, CutIn) == []  # `voice` itself decided the cut


async def test_heard_reports_word_timings(rig):
    voice, sent, mic, player, _ = rig
    await start(voice)
    mic.on_frame(LOUD)
    FakeStt.instances[0].on_final("불 켜")  # the owner spoke: the first sound after it is measured
    await say(voice)
    player.on_position(0, 16000 * 300 // 1000, False)  # 300 ms played
    player.on_position(0, 16000 * 400 // 1000, False)  # nothing new heard
    player.on_position(0, 8000, True)  # 500 ms: all of it
    heard = of(sent, Heard)
    assert [(h.seq, h.chars, h.settled) for h in heard] == [(0, 3, False), (0, None, True)]
    assert heard[0].first_sound_ms is not None and heard[0].first_sound_ms >= 0
    assert heard[1].first_sound_ms is None
    assert heard[0].message_id == MSG
    assert [h.tts for h in heard] == ["elevenlabs", "elevenlabs"]  # the provider that played it


async def test_local_frames_upstream(rig):
    voice, sent, mic, player, _ = rig
    await start(voice, stt=("local",), tts=("local",))
    assert FakeStt.instances == [] and FakeTts.instances == []
    mic.on_frame(SILENCE)
    mic.on_frame(LOUD)
    up = [BinaryFrame.unpack(m) for m in sent if isinstance(m, bytes)]
    assert [(k, s, bytes(p)) for k, s, p in up] == [(BinaryFrame.MIC, 0, SILENCE), (BinaryFrame.MIC, 1, LOUD)]
    voice.handle(SayLocal(seq=4, message_id=MSG, text="Hi.", sample_rate=44100))
    voice.frame(BinaryFrame.pack(BinaryFrame.TTS, 4, b"\x01\x00" * 882))
    voice.frame(BinaryFrame.pack(BinaryFrame.TTS, 4, b"\x01\x00" * 882))
    assert [(s, r, len(p)) for s, r, p in player.added] == [(4, 44100, 1764), (4, 44100, 1764)]
    player.on_position(4, 400, False)
    assert voice.said == "Hi."
    player.on_position(4, 1764, True)  # a Supertonic sentence counts only when it finished
    assert [(h.seq, h.chars, h.tts) for h in of(sent, Heard)] == [(4, None, "local")]


async def test_link_lost_closes_microphone(rig):
    voice, sent, mic, _, _ = rig
    await start(voice)
    voice.link_lost()
    await settle()
    assert not mic.running and of(sent, TalkEnded) == []


async def test_pre_listen_frames_replayed_at_talk_start(rig):
    voice, sent, mic, _, _ = rig
    voice.pre_listen()
    kept = [LOUD, SILENCE, b"\x01\x00" * (FRAME // 2)]
    for f in kept:
        mic.on_frame(f)
    assert sent == []  # kept in memory, nothing goes anywhere
    await start(voice, stt=("elevenlabs",))
    assert mic.starts == 1 and mic.running  # the running microphone was taken over, not started again
    live = b"\x02\x00" * (FRAME // 2)
    mic.on_frame(live)  # the pre-listen's own callback now serves the conversation
    assert FakeStt.instances[0].fed == [*kept, live]  # the kept frames through `_frame`, then the live one
    assert of(sent, SpeechStarted) == [SpeechStarted(conversation_id=CONV)]
    mic.on_lost()
    await settle()
    assert of(sent, TalkEnded) == [TalkEnded(conversation_id=CONV, reason="mic")]


async def test_pre_listen_dropped_after_timeout(rig, monkeypatch):
    voice, sent, mic, _, _ = rig
    monkeypatch.setattr(pre_listen, "PRE_LISTEN_MS", 40)
    voice.pre_listen()
    assert mic.running
    await asyncio.sleep(0.1)
    assert not mic.running and voice.early.listening is None and sent == []
    await start(voice, stt=("elevenlabs",))  # a later talk opens its own microphone
    assert mic.starts == 2 and mic.running


async def test_pre_listen_skipped_while_talk_open(rig):
    voice, _, mic, _, _ = rig
    await start(voice)
    voice.pre_listen()
    assert mic.starts == 1 and voice.early.listening is None


async def test_second_pre_listen_keeps_one_buffer(rig, monkeypatch):
    voice, _, mic, _, _ = rig
    monkeypatch.setattr(pre_listen, "PRE_LISTEN_MS", 100)  # at most 5 frames kept
    voice.pre_listen()
    first = voice.early.listening
    for i in range(7):
        mic.on_frame(bytes([i + 1]) * FRAME)
    voice.pre_listen()
    assert mic.starts == 1 and voice.early.listening is first
    assert [f[0] for f in first.frames] == [3, 4, 5, 6, 7]  # the oldest dropped at the cap


async def test_drop_pre_listen_stops_the_mic(rig):
    voice, _, mic, _, _ = rig
    voice.drop_pre_listen()  # nothing to drop
    assert mic.starts == 0
    voice.pre_listen()
    stale, dropped = mic.on_frame, voice.early.listening
    voice.drop_pre_listen()
    assert not mic.running and voice.early.listening is None
    stale(LOUD)  # a late frame of the dropped pre-listen is ignored
    assert dropped is not None and not dropped.frames
    voice.pre_listen()  # a link that drops while pre-listening closes it too
    voice.link_lost()
    assert not mic.running and voice.early.listening is None


async def test_mic_lost_ends_talk(rig):
    voice, sent, mic, _, _ = rig
    await start(voice)
    mic.on_lost()
    await settle()
    assert of(sent, TalkEnded) == [TalkEnded(conversation_id=CONV, reason="mic")]


@pytest.mark.skipif(not (vad.MODELS_DIR / vad.VAD).exists(), reason="Silero VAD not installed")
def test_silero_finds_the_recorded_speech():
    vad = device_voice.FrameVad()
    vad.reset()
    verdicts = [vad.speech(f) for f in frames(SPEECH)]
    assert not any(verdicts[:20])  # the leading 0.4 s of silence
    assert sum(verdicts) > 20  # the words: well over 0.4 s of speech


def test_player_callback_positions():
    """The real Player's stream callback, with no device: positions per piece, drained, a rate switch."""
    posted = []
    player = audio_io.Player(lambda f, *args: posted.append((f, args)))
    player.on_position = "position"
    player._stream, player._rate = object(), 16000  # as if open at 16 kHz
    player._queue.extend([[0, 16000, b"\x01\x00" * 400, 0], [1, 16000, b"\x02\x00" * 100, 0]])
    out = bytearray(640)
    player._callback(out, 320, None, None)
    assert posted == [("position", (0, 320, False))] and out == b"\x01\x00" * 320
    posted.clear()
    player._callback(out, 320, None, None)
    assert posted == [("position", (0, 400, False)), ("position", (1, 100, True))]
    assert out == b"\x01\x00" * 80 + b"\x02\x00" * 100 + bytes(280)  # then silence
    posted.clear()
    player._queue.append([2, 44100, b"\x03\x00" * 10, 0])
    player._callback(out, 320, None, None)
    assert posted == [(player._open, (44100,))] and out == bytes(640)


def test_mic_old_stream_end_does_not_end_the_new_one(monkeypatch):
    """A late `finished` from a closed stream reports nothing; the open stream's own end does."""
    streams = []

    class Stream:
        def __init__(self, **kw):
            self.finished = kw["finished_callback"]
            streams.append(self)

        def start(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(audio_io.sd, "RawInputStream", Stream)
    monkeypatch.setattr(audio_io, "_wasapi", lambda: {"default_input_device": 0})
    monkeypatch.setattr(audio_io, "communications", lambda: None)
    lost = []
    mic = audio_io.Mic(lambda f, *a: f(*a))
    mic.start(print, lambda: lost.append(1))
    mic.start(print, lambda: lost.append(2))
    streams[0].finished()  # the old stream's end, late
    assert lost == []
    streams[1].finished()  # the endpoint went away
    assert lost == [2]


class FakeDucker:
    def __init__(self):
        self.calls: list[str] = []

    async def down(self):
        self.calls.append("down")

    async def up(self):
        self.calls.append("up")


async def test_talk_ducks_and_end_restores(rig):
    voice = rig[0]
    voice.ducker = ducker = FakeDucker()
    await start(voice)
    assert ducker.calls == ["down"]
    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    assert ducker.calls == ["down", "up"]
    await start(voice)  # a second talk, then the link drops
    voice.link_lost()
    await settle()
    assert ducker.calls == ["down", "up", "down", "up"]


async def test_call_talk_reports_its_call_id(rig):
    voice = rig[0]
    calls, cid = [], uuid.uuid4()
    voice.on_call = calls.append
    voice.handle(TalkStart(conversation_id=CONV, stt=entries("azure"), tts=entries("local"), call_id=cid))
    voice.handle(TalkEnd(conversation_id=CONV))
    assert calls == [cid, None]


async def test_failing_on_call_still_ends_the_talk(rig):
    """A toast error at a call's end never leaves the talk open or the audio ducked."""
    voice = rig[0]
    voice.ducker = ducker = FakeDucker()

    def broken(call_id):
        if call_id is None:
            raise RuntimeError("toast failed")

    voice.on_call = broken
    voice.handle(TalkStart(conversation_id=CONV, stt=entries("azure"), tts=entries("local"), call_id=uuid.uuid4()))
    await settle()
    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    assert voice.talk is None and ducker.calls == ["down", "up"]


TOKEN_CASES = json.loads((Path(__file__).parents[4] / "contracts/device/token_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", TOKEN_CASES["cases"], ids=lambda c: c["name"])
def test_token_case(case, rig):
    """contracts/device/token_cases.json, which PhoneVoiceTest reads too."""
    voice = rig[0]

    def entry(t):
        name, seconds = (t, 600) if isinstance(t, str) else t
        return EntryToken(token=name, expires_at=datetime.now(UTC) + timedelta(seconds=seconds), region=None)

    for m in case["messages"]:
        voice._tokens(Tokens.model_validate({**m, **{k: [t and entry(t) for t in m[k]] for k in ("stt", "tts")}}))
    for key, margin in (("usable", 0), ("fresh", TOKEN_MARGIN_SECONDS)):
        for kind, want in case.get(key, {}).items():
            got = [(t := voice.tokens.get(kind, i, margin)) and t.token for i in range(len(want))]
            assert got == want, (key, kind)


async def test_mute_sends_silence_and_ends_the_turn(rig):
    """Muted, the microphone's frames go up as silence: the owner's speech ends as a pause and nothing is heard."""
    voice, sent, mic, _, _ = rig
    changes = []
    voice.on_change = lambda: changes.append((voice.talk is not None, voice.muted))
    await start(voice, stt=("local",), tts=("local",))
    mic.on_frame(LOUD)
    voice.mute(True)
    for _ in range(40):  # past LOCAL_PAUSE_MS of what is now silence
        mic.on_frame(LOUD)
    up = [bytes(p) for _, _, p in (BinaryFrame.unpack(m) for m in sent if isinstance(m, bytes))]
    assert up[0] == LOUD and set(up[1:]) == {SILENCE}
    assert len(of(sent, SpeechEnded)) == 1
    voice.mute(False)
    mic.on_frame(LOUD)
    assert BinaryFrame.unpack([m for m in sent if isinstance(m, bytes)][-1])[2] == LOUD
    # connecting, listening, muted, listening
    assert changes == [
        (True, False),
        (True, False),
        (True, True),
        (True, False),
    ]


async def test_mute_stops_windows_speech_and_unmute_starts_it(rig):
    """The `system` entry opens the microphone itself: silent frames never reach it."""
    voice, *_ = rig
    await start(voice, stt=("system",), tts=("local",))
    (stt,), calls = FakeStt.instances, []

    async def started(token):
        calls.append("start")

    async def closed():
        calls.append("close")

    stt.start, stt.close = started, closed
    voice.mute(True)
    await settle()
    voice.mute(False)
    await settle()
    assert calls == ["close", "start"]


async def test_windows_speech_taking_over_while_muted_stays_closed(rig):
    voice, *_ = rig
    await start(voice, stt=("azure", "system"), tts=("local",))
    voice.mute(True)
    (azure,) = FakeStt.instances
    azure.on_failed(ProviderError("gone"))
    await settle()
    assert FakeStt.instances[-1].name == "system" and FakeStt.instances[-1].closed


async def test_end_tells_voice_and_closes(rig):
    voice, sent, mic, _, _ = rig
    await start(voice, stt=("local",), tts=("local",))
    voice.mute(True)
    voice.end()
    assert of(sent, TalkEnded) == [TalkEnded(conversation_id=CONV, reason="owner")]
    assert voice.talk is None and not mic.running and not voice.muted
    voice.end()  # nothing open: nothing sent
    assert len(of(sent, TalkEnded)) == 1


async def test_the_state_and_the_words_follow_the_sound(rig):
    voice, _, mic, player, ear = rig
    assert voice.state == "connecting"
    await start(voice)
    assert voice.state == "listening"
    voice.handle(Say(seq=1, message_id=MSG, text="Hello."))
    await settle()
    assert (voice.state, voice.said) == ("listening", None)  # made, not heard yet
    player.on_position(1, 320, False)
    assert (voice.state, voice.said) == ("speaking", "Hello.")
    voice.mute(True)
    assert voice.state == "speaking"
    player.on_position(1, 8000, True)
    assert voice.state == "muted"
    voice.mute(False)
    voice.handle(Say(seq=2, message_id=MSG, text="More."))
    await settle()
    player.on_position(2, 320, False)
    ear["on"] = True
    mic.on_frame(LOUD)  # the owner speaks over Clark with earphones on
    assert voice.state == "paused"


async def test_the_level_is_the_sound_that_plays_or_is_heard(rig, monkeypatch):
    voice, _, mic, player, _ = rig
    monkeypatch.setattr(device_voice, "LEVEL_SECONDS", 0)
    levels = []
    voice.on_level = lambda value: levels.append(round(value, 3))
    await start(voice, tts=("local",))
    mic.on_frame(LOUD)
    mic.on_frame(SILENCE)
    voice.handle(SayLocal(seq=1, message_id=MSG, text="Hi.", sample_rate=16000))
    voice.frame(BinaryFrame.pack(BinaryFrame.TTS, 1, b"\x00\x40" * 640))
    player.on_position(1, 320, False)
    mic.on_frame(LOUD)  # Clark speaks: his voice is the level, not the microphone
    player.on_position(1, 640, True)
    voice.mute(True)
    mic.on_frame(LOUD)
    assert levels == [0.125, 0.0, 0.5, 0.0]


async def test_a_talk_ended_while_a_provider_connects_closes_it(rig):
    voice, *_ = rig
    FakeStt.hang = True
    await start(voice, stt=("azure",))
    assert len(FakeStt.instances) == 1 and not FakeStt.instances[0].closed
    voice.handle(TalkEnd(conversation_id=CONV))
    await settle()
    assert FakeStt.instances[0].closed  # Windows speech holds the microphone from its start


async def test_a_socket_closed_for_idleness_is_opened_again(rig):
    """Three quiet minutes end ElevenLabs' TTS socket. That is no failure: the same entry speaks on, on a new token."""
    voice, sent, _, player, _ = rig
    await start(voice)
    voice.handle(Tokens(stt=[], tts=[token("tts-fresh")], answers=TTS0))  # the one asked for as the first was spent
    FakeTts.asleep = 1
    await say(voice)
    assert [len(t.said) for t in FakeTts.instances] == [0, 1] and FakeTts.instances[1].token == "tts-fresh"
    assert player.added and of(sent, ProviderFailed) == []


async def test_an_entry_that_closes_again_at_once_is_given_up(rig):
    voice, _, _, _, _ = rig
    await start(voice, tts=("elevenlabs", "azure"))
    voice.handle(Tokens(stt=[], tts=[token("tts-fresh")], answers=TTS0))
    FakeTts.asleep = 2
    await say(voice)
    assert [(t.name, len(t.said)) for t in FakeTts.instances] == [("elevenlabs", 0), ("elevenlabs", 0), ("azure", 1)]


async def test_a_sound_no_words_follow_does_not_fill_the_memory(rig):
    """A cough gets no final text: the audio kept for a provider taking over stays the latest UTTERANCE_KEEP_MS."""
    voice, _, mic, _, _ = rig
    await start(voice, stt=("azure",))
    mic.on_frame(LOUD)
    for _ in range(UTTERANCE_KEEP_MS // 20 + 100):
        mic.on_frame(SILENCE)
    assert len(voice.turn.utterance) == UTTERANCE_KEEP_MS // 20
