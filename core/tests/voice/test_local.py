"""Local STT and TTS. The model tests are skipped until setup has fetched the voice
models into data/runtime/voice-models; they run on the device setting `compute` would give them (the Intel GPU here)."""

import asyncio
import threading

import numpy as np
import pytest

from clark.kernel import compute
from clark.voice import local_stt, local_tts, providers
from clark.voice.local_stt import Final, Onset

present = pytest.mark.skipif(
    not all(
        (local_stt.MODELS_DIR / name).exists()
        for name in (local_stt.WHISPER, local_stt.VAD, local_stt.SMART_TURN, local_tts.FOLDER)
    ),
    reason=f"voice models not in {local_stt.MODELS_DIR} (setup)",
)


def _device() -> str:
    return next((d.id for d in compute.detect() if d.kind == "intel_gpu"), "CPU")


@pytest.fixture
def on_device(monkeypatch):
    async def assigned(db, use):
        return _device()

    monkeypatch.setattr(compute, "assigned", assigned)
    monkeypatch.setattr(compute, "ov_device", assigned)


@pytest.fixture(scope="module")
def tts():
    return local_tts.LocalTts(None)


async def _pcm16k(tts, text: str) -> np.ndarray:
    """`text` spoken by Supertonic, resampled to 16 kHz. Supertonic starts from `np.random` noise, so the seed is fixed:
    otherwise every run hears a different rendition, and Smart Turn calls some of them complete at a comma."""
    np.random.seed(0)
    rate, frames = await tts.speak(text, providers.SUPERTONIC_VOICE)
    wav = np.frombuffer(b"".join(frames), dtype=np.int16).astype(np.float32)
    n = int(len(wav) * local_stt.RATE / rate)
    return np.interp(np.linspace(0, len(wav) - 1, n), np.arange(len(wav)), wav).astype(np.int16)


def _silence(ms: int) -> np.ndarray:
    return np.zeros(local_stt.RATE * ms // 1000, dtype=np.int16)


async def _feed(stt, pcm: np.ndarray) -> list:
    step = local_stt.RATE * local_tts.FRAME_MS // 1000
    events = []
    for i in range(0, len(pcm), step):
        events += await stt.feed(pcm[i : i + step].tobytes(), False)
    return events


@present
async def test_local_tts_first_frame(tts, on_device):
    rate, got = await tts.speak("새로운 보고가 세 건 있습니다.", providers.SUPERTONIC_VOICE)
    assert rate == 44100
    assert len(got[0]) == rate * local_tts.FRAME_MS // 1000 * 2  # 20 ms of s16le mono
    assert {len(f) for f in got} == {len(got[0])}  # the last frame is padded to a whole frame
    assert 1.0 < len(got) * local_tts.FRAME_MS / 1000 < 4.0
    assert max(np.abs(np.frombuffer(b"".join(got), dtype=np.int16))) > 100  # not silence; one frame may be a pause


@present
async def test_local_stt_final_on_fixture(tts, on_device):
    stt = local_stt.LocalStt(None)
    await stt.load()
    speech = await _pcm16k(tts, "내일 오전 열 시 회의 일정을 알려줘.")
    events = await _feed(stt, np.concatenate([_silence(500), speech, _silence(3500)]))
    assert isinstance(events[0], Onset)
    finals = [e for e in events if isinstance(e, Final)]
    assert len(finals) == 1, events
    assert "회의" in finals[0].text and "일정" in finals[0].text, finals[0].text
    assert finals[0].marks["final"] >= 0


@present
async def test_local_stt_no_final_mid_pause(tts, on_device):
    stt = local_stt.LocalStt(None)
    await stt.load()
    first = await _pcm16k(tts, "내일 오전 열 시에,")
    second = await _pcm16k(tts, "회의 일정을 알려줘.")
    events = await _feed(stt, np.concatenate([_silence(500), first, _silence(400), second, _silence(3500)]))
    finals = [e for e in events if isinstance(e, Final)]
    assert len(finals) == 1, events
    assert "회의" in finals[0].text and "일정" in finals[0].text, finals[0].text


class FakeVad(local_stt.Vad):
    """The real windowing (`windows`, `reset`), no model."""

    def __init__(self):
        self.reset()

    def prob(self, window):
        return float(np.abs(window).max() > 0.1)  # loud is speech


class FakeTurn:
    def complete(self, audio):
        return True


@pytest.fixture
def fake_stt(monkeypatch):
    """A LocalStt on fake models: loud frames are speech, every pause is complete; whisper answers `said`."""
    calls, clock = {"text": 0, "said": ""}, {"now": 0.0}

    async def cpu(db, use):
        return "CPU"

    class Whisper:
        def __init__(self, device):
            pass

        def text(self, audio):
            calls["text"] += 1
            if "release" in calls:  # held mid-feed until the test releases it
                calls["entered"].set()
                calls["release"].wait(WAIT_SECONDS)
            return calls["said"]

    monkeypatch.setattr(compute, "assigned", cpu)
    monkeypatch.setattr(compute, "ov_device", cpu)
    monkeypatch.setattr(local_stt, "_cpu_models", lambda: (FakeVad(), FakeTurn()))
    monkeypatch.setattr(local_stt.time, "perf_counter", lambda: clock["now"])
    return local_stt.LocalStt(None, load=Whisper), calls, clock


WAIT_SECONDS = 5
LOUD = (np.ones(320) * 8000).astype(np.int16).tobytes()  # 20 ms
QUIET = np.zeros(320, dtype=np.int16).tobytes()


async def _frames(stt, frame, count, clark_speaking=False):
    events = []
    for _ in range(count):
        events += await stt.feed(frame, clark_speaking)
    return events


async def test_utterance_without_words_gives_an_empty_final(fake_stt):
    """A cough ends the owner's turn too: the server needs it to know the owner stopped speaking."""
    stt, _, _ = fake_stt
    events = await _frames(stt, LOUD, 10) + await _frames(stt, QUIET, 20)
    assert [type(e) for e in events] == [Onset, Final] and events[1].text == ""


@pytest.mark.parametrize(
    "answers, quiet_ms",
    [
        ([False, True], local_stt.LOCAL_PAUSE_MS + local_stt.RECHECK_MS),  # a misread ending is caught at the next ask
        ([False] * 99, local_stt.TURN_STOP_MS),  # a pause that stays unfinished ends at TURN_STOP_MS, as before
    ],
)
async def test_smart_turn_is_asked_again_while_the_pause_goes_on(fake_stt, monkeypatch, answers, quiet_ms):
    stt, _, _ = fake_stt
    asked = []

    class Turn:
        def complete(self, audio):
            asked.append(len(audio))
            return answers[len(asked) - 1]

    monkeypatch.setattr(local_stt, "_cpu_models", lambda: (FakeVad(), Turn()))
    events = await _frames(stt, LOUD, 10)
    frames = 0
    while not any(isinstance(e, Final) for e in events):
        events += await _frames(stt, QUIET, 1)
        frames += 1
        assert frames <= local_stt.TURN_STOP_MS // 20 + 10, "no final by TURN_STOP_MS"
    # the VAD's 32 ms windows lag the 20 ms frames by up to a window or two
    assert quiet_ms <= frames * 20 <= quiet_ms + 100, (frames, asked)
    assert asked == sorted(asked) and len(set(asked)) == len(asked)  # each ask saw a longer pause


async def test_partial_decodes_are_paced_by_the_wall_clock(fake_stt):
    """Audio arriving in a burst (a backlog) never starts a decode per LOCAL_PAUSE_MS of audio: at least
    LOCAL_PAUSE_MS of wall time lies between the end of one decode and the start of the next."""
    stt, calls, clock = fake_stt
    calls["said"] = "잠깐"
    events = await _frames(stt, LOUD, 100, clark_speaking=True)  # 2 s of audio at one instant
    assert calls["text"] == 0 and not [e for e in events if isinstance(e, local_stt.Word)]
    clock["now"] = 0.25
    events = await _frames(stt, LOUD, 100, clark_speaking=True)
    assert calls["text"] == 1 and len([e for e in events if isinstance(e, local_stt.Word)]) == 1


async def test_whisper_runs_while_smart_turn_decides(fake_stt, monkeypatch):
    """The decode of a pause starts before Smart Turn's answer, once per pause whichever ask ends the turn."""
    stt, calls, _ = fake_stt
    calls.update(said="안녕", entered=threading.Event(), release=threading.Event())
    calls["release"].set()
    answers, seen = [False, True], []

    class Turn:
        def complete(self, audio):
            seen.append(calls["entered"].wait(WAIT_SECONDS))  # whisper is at work before the first answer
            return answers[len(seen) - 1]

    monkeypatch.setattr(local_stt, "_cpu_models", lambda: (FakeVad(), Turn()))
    events = await _frames(stt, LOUD, 10)
    while not any(isinstance(e, Final) for e in events):
        events += await _frames(stt, QUIET, 1)
    assert seen == [True, True] and calls["text"] == 1 and events[-1].text == "안녕"


async def test_speech_that_goes_on_drops_the_early_text(fake_stt, monkeypatch):
    stt, _calls, _ = fake_stt
    heard = []

    async def text(audio):
        heard.append(len(audio))
        return f"{len(heard)}번"

    stt._text = text
    answers = [False, True]
    monkeypatch.setattr(
        local_stt, "_cpu_models", lambda: (FakeVad(), type("T", (), {"complete": lambda _, a: answers.pop(0)})())
    )
    events = await _frames(stt, LOUD, 10) + await _frames(stt, QUIET, 15)  # asked once: unfinished
    events += await _frames(stt, LOUD, 10) + await _frames(stt, QUIET, 15)
    assert [e.text for e in events if isinstance(e, Final)] == ["2번"]
    assert len(heard) == 2 and heard[1] > heard[0] + local_stt.RATE // 5  # the whole utterance, both parts


async def test_reset_during_a_feed_waits_for_it(fake_stt):
    """reset() while a feed awaits whisper: that feed returns nothing and leaves clean state; the next feed starts
    from it, and feeds never overlap."""
    stt, calls, _ = fake_stt
    calls.update(said="안녕", entered=threading.Event(), release=threading.Event())
    assert [type(e) for e in await _frames(stt, LOUD, 10)] == [Onset]
    old = asyncio.create_task(stt.feed(QUIET * 20, False))  # the pause ends the turn: whisper runs and is held
    await asyncio.to_thread(calls["entered"].wait, WAIT_SECONDS)
    second = asyncio.create_task(stt.feed(LOUD * 2, False))  # waits for the running feed
    await asyncio.sleep(0)  # it is waiting on the lock now
    stt.reset()
    calls["release"].set()
    assert await old == []
    assert [type(e) for e in await second] == [Onset]  # a new utterance on clean state
    assert len(stt._audio) <= local_stt.VAD_WINDOW


async def test_reset_forgets_the_utterance(fake_stt):
    stt, calls, _ = fake_stt
    calls["said"] = "안녕"
    assert [type(e) for e in await _frames(stt, LOUD, 10)] == [Onset]
    stt.reset()
    assert await _frames(stt, QUIET, 200) == []  # the old utterance never ends in a Final
    assert [type(e) for e in await _frames(stt, LOUD, 10)] == [Onset]


def test_tts_pads_to_levels_off_the_cpu():
    """Off the CPU each session sees a few input lengths (a GPU compiles every new one); outputs are cut back."""
    assert [local_tts._level(n, 32) for n in (0, 1, 32, 33, 64, 65, 128, 129)] == [0, 0, 0, 1, 1, 2, 2, 3]

    class Port:
        def __init__(self, name):
            self.name = name

        def get_any_name(self):
            return self.name

    seen = []

    def compiled(feeds):
        seen.append({k: v.shape for k, v in feeds.items()})
        return {Port("denoised_latent"): feeds["noisy_latent"] + 1, Port("wav_tts"): np.zeros((1, 64 * 3))}

    session = object.__new__(local_tts._OvSession)
    session._compiled, session._pad, session._wav_per_latent = compiled, True, 3
    latent, wav = session.run(
        None,
        {
            "noisy_latent": np.zeros((1, 144, 40)),
            "latent_mask": np.ones((1, 1, 40)),
            "text_emb": np.zeros((1, 256, 20)),
            "text_mask": np.ones((1, 1, 20)),
            "current_step": np.zeros(1),
        },
    )
    assert seen == [
        {
            "noisy_latent": (1, 144, 64),
            "latent_mask": (1, 1, 64),
            "text_emb": (1, 256, 64),
            "text_mask": (1, 1, 64),
            "current_step": (1,),
        }
    ]
    assert latent.shape == (1, 144, 40) and wav.shape == (1, 120)


@present
async def test_local_stt_word_while_clark_speaks(tts, on_device):
    """Talking over Clark: a partial decode finds a word before the turn ends."""
    stt = local_stt.LocalStt(None)
    await stt.load()
    speech = await _pcm16k(tts, "잠깐만, 그만 말해 줘.")
    step = local_stt.RATE * local_tts.FRAME_MS // 1000
    events = []
    for i in range(0, len(speech), step):
        events += await stt.feed(speech[i : i + step].tobytes(), True)
        await asyncio.sleep(local_tts.FRAME_MS / 1000)  # real time, as a microphone sends it
    assert any(isinstance(e, local_stt.Word) for e in events), events


async def test_local_reloads_on_compute_change(monkeypatch):
    """Both load at `voice` start on their assigned devices and load again when setting `compute` changes; the old
    model goes first (one lock per use, as mem/tools Models)."""
    assigned, made, reads = {"stt": "GPU.0", "tts": "GPU.0"}, [], []

    async def fake_assigned(db, use):
        reads.append(use)
        return assigned[use]

    class Engine:
        def __init__(self, device):
            made.append(("tts", device))

        def synthesize(self, text, voice):
            return 44100, np.ones(441 * 3, dtype=np.float32) * 0.5

    monkeypatch.setattr(compute, "assigned", fake_assigned)
    monkeypatch.setattr(compute, "ov_device", fake_assigned)
    monkeypatch.setattr(local_stt, "_cpu_models", lambda: (None, None))
    tts = local_tts.LocalTts(None, load=Engine)
    stt = local_stt.LocalStt(None, load=lambda device: made.append(("stt", device)))
    await tts.load()
    await stt.load()
    _, frames = await tts.speak("하나.", "F1")
    assert [len(f) for f in frames] == [1764, 1764]  # 30 ms padded to two 20 ms frames of 882 samples
    assigned.update(stt="CPU", tts="CPU")
    before = len(reads)
    await tts.speak("둘.", "F1")  # a sentence never reads the setting: the hosted database is off the latency path
    assert len(reads) == before and made == [("tts", "GPU.0"), ("stt", "GPU.0")]
    await tts.load()  # `voice` loads again when it sees setting `compute` change
    await stt.load()
    assert made == [("tts", "GPU.0"), ("stt", "GPU.0"), ("tts", "CPU"), ("stt", "CPU")]


async def test_on_pause_called_once_before_smart_turn(fake_stt, monkeypatch):
    """The pause is announced when the silence first reaches LOCAL_PAUSE_MS, before Smart Turn; rechecks do not repeat
    it."""
    order, answers = [], [False, False, True]

    class Turn:
        def complete(self, audio):
            order.append("turn")
            return answers[order.count("turn") - 1]

    monkeypatch.setattr(local_stt, "_cpu_models", lambda: (FakeVad(), Turn()))
    stt = local_stt.LocalStt(None, load=fake_stt[0]._load)
    stt.on_pause = lambda: order.append("pause")
    events = await _frames(stt, LOUD, 10)
    while not any(isinstance(e, Final) for e in events):
        events += await _frames(stt, QUIET, 1)
    assert order == ["pause", "turn", "turn", "turn"]
