"""The pieces of `DeviceVoice` alone, each with only what it is given."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from clark.device import pre_listen
from clark.device.cloud import ProviderError
from clark.device.entry_problems import EntryProblems
from clark.device.owner_turn import OwnerTurn
from clark.device.playback import Playback
from clark.device.pre_listen import PreListen
from clark.device.provider_tokens import ProviderTokens
from clark.protocol.contracts import (
    EntryToken,
    Heard,
    Positions,
    ProviderEntry,
    ProviderFailed,
    Say,
    Tokens,
    TokensWanted,
)
from clark.protocol.device import LOCAL_PAUSE_MS, PRE_SPEECH_MS


def token(name: str, expires: float) -> EntryToken:
    return EntryToken(token=name, expires_at=datetime.fromtimestamp(expires, UTC), region=None)


async def test_a_token_is_asked_for_once_and_its_waiter_gets_the_answer():
    sent, up = [], True
    tokens = ProviderTokens(lambda m: up and not sent.append(m), lambda: 1000.0)
    waiting = [asyncio.create_task(tokens.ask("stt", 1)) for _ in range(2)]
    await asyncio.sleep(0)
    assert sent == [TokensWanted(stt=[1], tts=[])]
    tokens.take(Tokens(stt=[None, token("a", 1010)], tts=[], answers=Positions(stt=[1], tts=[])))
    assert [t and t.token for t in await asyncio.gather(*waiting)] == ["a", "a"] and not tokens.pending
    assert tokens.get("stt", 1) is not None and tokens.get("stt", 1, margin=10) is None and tokens.get("stt", 5) is None
    asked = asyncio.create_task(tokens.ask("tts", 0))
    await asyncio.sleep(0)
    tokens.link_lost()  # no answer comes over a lost link
    assert await asked is None and not tokens.pending
    up = False
    assert await tokens.ask("tts", 0) is None and not tokens.pending


class Mic:
    running = False

    def start(self, on_frame, on_lost):
        self.on_frame, self.on_lost, self.running = on_frame, on_lost, True

    def stop(self):
        self.running = False


async def test_a_taken_microphone_feeds_the_conversation_and_never_times_out(monkeypatch):
    monkeypatch.setattr(pre_listen, "PRE_LISTEN_MS", 40)
    mic, live, lost = Mic(), [], []
    early = PreListen(mic)
    assert early.take(live.append, lambda: None) is None  # no key was held
    early.start()
    mic.on_frame(b"kept")
    assert list(early.take(live.append, lambda: lost.append(True)) or ()) == [b"kept"]
    mic.on_frame(b"live")
    mic.on_lost()
    await asyncio.sleep(0.1)
    early.drop()  # the conversation's microphone is not this one's to close
    assert live == [b"live"] and lost == [True] and mic.running


def test_a_turn_starts_with_what_came_before_it_and_ends_at_the_pause():
    class Vad:
        def speech(self, pcm):
            return any(pcm)

    now = [0.0]
    turn = OwnerTurn(Vad(), lambda: now[0])
    silence, loud = bytes(640), b"\x01" * 640
    before = PRE_SPEECH_MS // 20
    assert [turn.frame(silence, True) for _ in range(before + 5)] == [None] * (before + 5)
    now[0] = 7.0
    assert [turn.frame(loud, True), turn.frame(loud, True)] == ["onset", None]
    assert list(turn.utterance or ()) == [silence] * before + [loud] * 2
    now[0] = 8.0
    ends = [turn.frame(silence, True) for _ in range(LOCAL_PAUSE_MS // 20 + 1)]
    assert ends == [None] * (LOCAL_PAUSE_MS // 20 - 1) + ["pause", None] and turn.last_speech == 7.0
    turn.final()
    assert turn.frame(loud, False) == "onset" and turn.utterance is None  # local STT: nothing is kept


class Player:
    def __init__(self):
        self.added: list[tuple[int, int]] = []

    def add(self, seq, rate, pcm):
        self.added.append((seq, len(pcm)))

    def clear(self):
        self.added.clear()


def test_a_failed_sentence_settles_at_what_was_heard_and_the_next_one_whole():
    player, sent, now = Player(), [], [10.0]
    playback = Playback(player, lambda m: not sent.append(m), lambda: now[0], lambda pcm: None)
    ids, provider = [uuid4(), uuid4()], object()
    for seq, id_ in enumerate(ids):
        playback.add(Say(seq=seq, message_id=id_, text="abcdef"))
    first, second = playback.sentences.values()
    first.pcm += bytes(6400)  # 200 ms at 16 kHz
    first.timings, first.speaking = [(100, 3), (200, 6)], provider
    second.pcm += bytes(3200)
    second.complete = True
    playback.speech_end = 9.5
    playback.pump()
    assert player.added == [(0, 6400)]  # the first is still arriving
    playback.position(0, 1600, False)
    assert playback.speaking and sent == [Heard(message_id=ids[0], seq=0, chars=3, first_sound_ms=500)]
    playback.pause()
    assert not playback.speaking and player.added == []
    playback.resume()
    assert player.added == [(0, 6400)]  # again from its start
    playback.position(0, 1600, False)
    playback.provider_failed(provider)
    playback.pump()
    playback.position(0, 3200, False)
    playback.position(1, 1600, True)
    assert sent[1:] == [
        Heard(message_id=ids[0], seq=0, chars=6, first_sound_ms=None, settled=True),
        Heard(message_id=ids[1], seq=1, chars=None, first_sound_ms=None, settled=True),
    ]
    assert not playback.sentences and not playback.speaking


def test_a_failing_entry_is_told_once_a_run_and_never_an_sdk_text():
    sent = []
    problems = EntryProblems(lambda m: not sent.append(m))
    azure = ProviderEntry(provider="azure")
    problems.failed("stt", 0, azure, ProviderError("quota"))
    problems.failed("stt", 0, azure, ProviderError("quota"))
    problems.works("stt", 1, azure)  # another entry works: the run goes on
    problems.failed("stt", 0, azure, ProviderError("quota"))
    problems.works("stt", 0, azure)
    problems.failed("stt", 0, azure, ValueError("token=abc"))
    assert sent == [
        ProviderFailed(kind="stt", index=0, why="quota"),
        ProviderFailed(kind="stt", index=0, why="ValueError"),
    ]
