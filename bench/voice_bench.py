"""Latency of a voice conversation on the phone: STT x TTS x Core's model (docs/research/voice-latency.md).

Owner-run: python -X utf8 bench/voice_bench.py [pilot|sweep|run|all|summary]   (all: sweep, then run; the default)
Needs: this repo's Clark running, the phone on adb with Clark's debug build as its digital assistant, and a usable
elevenlabs key (the utterances' voice) and azure key in the key pool (Settings → Accounts and keys, D-DY). Nobody
speaks: the debug build replaces the microphone's sound with the bench's utterances (BenchReceiver), and the assist key
opens each conversation.

Every mark is on the phone's clock (logcat tag ClarkBench):
  press -> STT  = stt_ready - shown   (the assist gesture to the STT entry taking audio)
  answer        = first_sound - say_end   (the utterance's last sample to Clark's first sound)
`sweep` speaks at fixed delays after the gesture and checks what was recognized: when talking may really start.
One JSON line per trial goes to bench/voice-results.jsonl. The owner's voice lists and Core's model are put back at the
end, whatever happens; the bench holds .superpowers/bench.lock like the other measurements.
"""

import asyncio
import contextlib
import json
import math
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
UTTERANCES = HERE / "voice-utterances"  # made by `prepare` (not committed)
RESULTS = HERE / "voice-results.jsonl"
LOCK = Path(os.environ.get("CLARK_BENCH_LOCK", r"D:\projects\clark\.superpowers\bench.lock"))
ADB = shutil.which("adb") or os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe")
PACKAGE = "com.aston4215.clark"
PHONE_DIR = f"/sdcard/Android/data/{PACKAGE}/files/bench"
KEY = os.environ.get("CLARK_BENCH_KEY", "KEYCODE_ASSIST")  # what adb presses for the side key
RATE = 16_000
RUNS, WARMUPS = 10, 2  # per cell and pass; two passes, the second in reversed model order
OFFSETS, SWEEP_RUNS = (0, 250, 500, 1000, 1500), 5  # ms after the gesture; per STT and offset
QUIET_S = 4.0  # nothing new this long after the last sentence played: the answer is over
RESTART_S = 30  # Core's process restarts after its models change
ANSWER_TIMEOUT_S = 180
HAIKU = "claude-haiku-5-5"
# Core's models to measure, e.g. CLARK_BENCH_MODELS=haiku for a subset. The local model is out (D-DV).
MODELS = os.environ.get("CLARK_BENCH_MODELS", "opus,haiku").split(",")
SWEEP_MODEL = "haiku" if "haiku" in MODELS else MODELS[-1]  # the sweep scores recognition; any answering model does
UTTERANCE_MODEL = "eleven_multilingual_v2"

# Short turns Core answers without a tool; `prepare` speaks them with ElevenLabs (neither STT's own voice).
SENTENCES = {
    "u01": "안녕, 오늘 기분 어때?",
    "u02": "짧은 농담 하나 해 줘.",
    "u03": "물은 몇 도에서 끓어?",
    "u04": "한국의 수도는 어디야?",
    "u05": "사과는 무슨 색이야?",  # no numbers: Azure writes "일 더하기 일" as "1 + 1", a CER of 0.625
    "u06": "하늘이 파란 이유를 한 문장으로 말해 줘.",
    "u07": "좋은 아침 인사 한마디 해 줘.",
    "u08": "오늘 저녁 메뉴 하나만 추천해 줘.",
    "u09": "일주일은 며칠이야?",
    "u10": "고마워, 잘 들었어.",
}


# --- pure helpers (checked by demo())


def rank(values: list[int], p: float) -> int:
    """Nearest rank, as `voice.stats` (Settings → Voice)."""
    return sorted(values)[math.ceil(p * len(values)) - 1]


def cer(ref: str, hyp: str) -> float:
    """Character error rate over letters and digits only (spaces and punctuation are not scored)."""
    r, h = [c for c in ref if c.isalnum()], [c for c in hyp if c.isalnum()]
    row = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        prev, row[0] = row[0], i
        for j, hc in enumerate(h, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (rc != hc))
    return row[len(h)] / max(len(r), 1)


def trim(pcm: bytes, threshold: int = 500, pad_ms: int = 30) -> bytes:
    """Cuts silence before and after the speech (16-bit samples under `threshold`), keeping `pad_ms` before it and
    nothing after it, so the file's end is the speech end."""
    samples = memoryview(pcm).cast("h")
    loud = [i for i, s in enumerate(samples) if abs(s) >= threshold]
    if not loud:
        return b""
    first = max(0, loud[0] - pad_ms * RATE // 1000)
    return pcm[first * 2 : (loud[-1] + 1) * 2]


def parse_mark(line: str) -> tuple[str, int, str] | None:
    """`name ms [detail]` from a ClarkBench line; None for anything else (logcat's own lines)."""
    parts = line.strip().split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1]), parts[2] if len(parts) > 2 else ""


def cells() -> list[tuple[str, str, str]]:
    return [(s, t, m) for m in ("opus", "haiku") for s in ("azure", "local") for t in ("azure", "local")]


def summarize(rows: list[dict]) -> dict[str, dict]:
    """`stt/tts/model` -> n and p50/p90 of press_ms and answer_ms over the ok, measured (not warm-up) trials."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("kind") != "run" or r.get("warmup") or not r.get("ok"):
            continue
        s = out.setdefault(f"{r['stt']}/{r['tts']}/{r['model']}", {"press_ms": [], "answer_ms": [], "cer": []})
        s["press_ms"].append(r["press_ms"])
        s["answer_ms"].append(r["answer_ms"])
        s["cer"].append(r["cer"])
    return {
        k: {"n": len(v["answer_ms"]), "cer": round(sum(v["cer"]) / len(v["cer"]), 3)}
        | {t: {"p50": rank(v[t], 0.5), "p90": rank(v[t], 0.9)} for t in ("press_ms", "answer_ms")}
        for k, v in out.items()
    }


def demo() -> None:
    assert rank([5, 1, 3], 0.5) == 3 and rank(list(range(1, 11)), 0.9) == 9
    assert cer("물은 몇 도?", "물은 몇도") == 0 and cer("abcd", "abxd") == 0.25 and cer("", "x") == 1
    loud = (0).to_bytes(2, "little", signed=True) * 1000 + (900).to_bytes(2, "little", signed=True) * 10
    assert trim(loud + bytes(4000)) == loud[-(10 + 480) * 2 :]  # 30 ms before, nothing after
    assert parse_mark("say_end 123456") == ("say_end", 123456, "")
    assert parse_mark("stt_ready 5 azure") == ("stt_ready", 5, "azure")
    assert parse_mark("--------- beginning of main") is None
    assert len(cells()) == 8
    row = {"kind": "run", "ok": True, "stt": "a", "tts": "b", "model": "m", "press_ms": 10, "answer_ms": 20, "cer": 0}
    assert summarize([row, row | {"warmup": True}])["a/b/m"]["n"] == 1
    print("demo ok")


# --- the phone


def adb(*args: str, timeout: float = 30) -> str:
    done = subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout, check=False)
    if done.returncode:
        raise RuntimeError(f"adb {' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def bench_broadcast(**extras: str | int | bool) -> None:
    flags = []
    for k, v in extras.items():
        flag = "--ez" if isinstance(v, bool) else "--el" if isinstance(v, int) else "--es"
        flags += [flag, k, str(v).lower() if isinstance(v, bool) else str(v)]
    out = adb("shell", "am", "broadcast", "-a", f"{PACKAGE}.BENCH", "-n", f"{PACKAGE}/.voice.BenchReceiver", *flags)
    if "result=0" not in out:
        raise RuntimeError(f"the bench broadcast was not received (is the debug build installed?): {out.strip()}")


class Marks:
    """The phone's ClarkBench lines, read by a thread; `wait` returns a mark seen since the last `clear`."""

    def __init__(self) -> None:
        adb("logcat", "-c")
        self.proc = subprocess.Popen(
            [ADB, "logcat", "-v", "raw", "-s", "ClarkBench:D"],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.lines: queue.Queue = queue.Queue()
        self.seen: list[tuple[str, int, str]] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout or []:
            if (mark := parse_mark(line)) is not None:
                self.lines.put(mark)

    def _pull(self, timeout: float) -> bool:
        try:
            self.seen.append(self.lines.get(timeout=timeout))
            return True
        except queue.Empty:
            return False

    def clear(self) -> None:
        while self._pull(0):
            pass
        self.seen = []

    def wait(self, name: str, timeout: float) -> tuple[int, str] | None:
        deadline = time.monotonic() + timeout
        while True:
            for n, ms, detail in self.seen:
                if n == name:
                    return ms, detail
            left = deadline - time.monotonic()
            if left <= 0 or not self._pull(left):
                return None

    def answer_over(self, timeout: float) -> bool:
        """The last sentence played and no new one came for QUIET_S."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            names = [n for n, _, _ in self.seen]
            last_quiet = max((i for i, n in enumerate(names) if n == "quiet"), default=-1)
            if last_quiet >= 0 and "sentence" not in names[last_quiet:]:
                if not self._pull(QUIET_S):
                    return True
            else:
                self._pull(min(1.0, max(deadline - time.monotonic(), 0)))
        return False

    def close(self) -> None:
        self.proc.kill()


# --- utterances


async def pool_value(db, provider: str) -> str:
    """The value of the provider's first usable pool key (D-DY) that has one in the keyring."""
    from clark.kernel.keys import KeyStore, secret_name
    from clark.kernel.secrets import secret

    for k in await KeyStore(db).usable(provider):
        if value := secret(secret_name(k.id)):
            return value
    raise SystemExit(f"No usable {provider} key: add one on Settings → Accounts and keys.")


def prepare(key: str) -> None:
    """Speaks SENTENCES with ElevenLabs into bench/voice-utterances (16 kHz mono s16le, trimmed) and pushes them.
    `key` is an ElevenLabs key value (`pool_value`)."""
    from clark.voice.providers import ELEVENLABS_VOICE

    UTTERANCES.mkdir(exist_ok=True)
    for uid, text in SENTENCES.items():
        path = UTTERANCES / f"{uid}.pcm"
        if path.exists():
            continue
        request = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE}?output_format=pcm_16000",
            data=json.dumps({"text": text, "model_id": UTTERANCE_MODEL}).encode(),
            headers={"xi-api-key": key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            pcm = trim(response.read())
        if not pcm:
            raise SystemExit(f"{uid}: ElevenLabs returned silence.")
        path.write_bytes(pcm)
        print(f"{uid}: {len(pcm) // 32} ms")
    adb("shell", "mkdir", "-p", PHONE_DIR)
    for path in sorted(UTTERANCES.glob("*.pcm")):
        adb("push", str(path), f"{PHONE_DIR}/{path.name}", timeout=60)


# --- Clark's settings


class Setup:
    """The voice lists and Core's model per cell; the owner's are read first and put back by `restore`. The keys come
    from the pool (D-DY): the Azure entry needs a usable azure key, whose region travels with the token."""

    def __init__(self, db) -> None:
        self.db = db

    async def load(self) -> None:
        from clark.kernel.keys import KeyStore

        self.core = await self.db.core()
        self.stt0, self.tts0 = await self.db.setting("voice.stt"), await self.db.setting("voice.tts")
        if not await KeyStore(self.db).ready("azure"):
            raise SystemExit("No usable azure key: add one on Settings → Accounts and keys.")
        if not self.core["model"]:
            raise SystemExit("Core has no model: set it on the Agents page.")
        cloud = {"provider": "azure"}
        self.stt = {"azure": [cloud], "local": [{"provider": "local"}]}
        tts_azure = next((e for e in self.tts0 if e["provider"] == "azure"), cloud)
        self.tts = {"azure": [tts_azure], "local": [{"provider": "local"}]}
        opus = self.core["model"]
        self.models = {"opus": opus, "haiku": opus | {"model": HAIKU}}
        self.model_now = None

    async def apply(self, stt: str, tts: str, model: str) -> None:
        await self.db.update("settings", {"value": self.stt[stt]}, key="voice.stt")
        await self.db.update("settings", {"value": self.tts[tts]}, key="voice.tts")
        if model != self.model_now:
            await self.db.update("agents", {"model": self.models[model]}, id=self.core["id"])
            self.model_now = model
            print(f"Core's model: {model}; waiting {RESTART_S} s for its restart", flush=True)
            await asyncio.sleep(RESTART_S)

    async def restore(self) -> None:
        await self.db.update("settings", {"value": self.stt0}, key="voice.stt")
        await self.db.update("settings", {"value": self.tts0}, key="voice.tts")
        await self.db.update("agents", {"model": self.core["model"]}, id=self.core["id"])


# --- trials


async def end_talk(db, phone: str, marks: Marks) -> None:
    await db.insert("talk_requests", {"action": "end", "device_id": phone})
    marks.wait("ended", 5)  # none when no conversation was open


async def recognized(db, phone: str) -> tuple[str, dict]:
    """The text and voice_turns marks of the phone's latest conversation's first turn ('' and {} when none)."""
    convs = await db.select("conversations", order="opened_at", device_id=phone)
    if not convs:
        return "", {}
    turns = await db.select("voice_turns", order="id", conversation_id=convs[-1]["id"])
    if not turns:
        return "", {}
    msg = await db.select("messages", id=turns[0]["message_id"]) if turns[0]["message_id"] else []
    return (msg[0]["body"] if msg else ""), turns[0]["marks"] | {"tts": turns[0]["tts"]}


async def trial(db, phone: str, marks: Marks, uid: str, at_ms: int | None = None) -> dict:
    await end_talk(db, phone, marks)
    await asyncio.sleep(1)
    marks.clear()
    if at_ms is not None:  # armed before the gesture: it starts at_ms after it, whatever is ready
        bench_broadcast(file=f"{uid}.pcm", at_ms=at_ms)
    adb("shell", "input", "keyevent", KEY)
    row: dict = {"utterance": uid, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    got = {n: marks.wait(n, 20) for n in ("shown", "talk_start", "mic_open", "stt_ready")}
    if got["shown"] is None or got["stt_ready"] is None:
        row["error"] = "no shown" if got["shown"] is None else "no stt_ready"
        return row | {"ok": False}
    shown = got["shown"][0]
    row |= {f"{n}_ms": v[0] - shown for n, v in got.items() if v is not None and n != "shown"}
    row["press_ms"], row["stt_used"] = got["stt_ready"][0] - shown, got["stt_ready"][1]
    if at_ms is None:
        bench_broadcast(file=f"{uid}.pcm")
    say_start, say_end = marks.wait("say_start", 20), marks.wait("say_end", 30)
    first = marks.wait("first_sound", ANSWER_TIMEOUT_S)
    if say_end is None or first is None:
        row["error"] = "no say_end" if say_end is None else "no first_sound"
        await end_talk(db, phone, marks)
        return row | {"ok": False}
    row["skipped_ms"] = int(say_start[1].split("=")[1]) if say_start and "=" in say_start[1] else 0
    row["answer_ms"], row["tts_used"] = first[0] - say_end[0], first[1]
    if not marks.answer_over(ANSWER_TIMEOUT_S):
        row["note"] = "answer still playing at the timeout"
    await end_talk(db, phone, marks)
    text, turn = await recognized(db, phone)
    row |= {"heard": text, "cer": round(cer(SENTENCES[uid], text), 3), "turn_marks": turn}
    return row | {"ok": True}


def record(row: dict) -> None:
    with RESULTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    shown = {
        k: row.get(k)
        for k in ("stt", "tts", "model", "utterance", "offset_ms", "press_ms", "answer_ms", "cer", "error")
        if row.get(k) is not None
    }
    print(("warm-up " if row.get("warmup") else "") + json.dumps(shown, ensure_ascii=False), flush=True)


async def sweep(db, setup: Setup, phone: str, marks: Marks, label: str) -> None:
    """Speech starting OFFSETS ms after the gesture, per STT (SWEEP_MODEL, Azure TTS): what of it was recognized."""
    uids = list(SENTENCES)
    for stt in ("azure", "local"):
        await setup.apply(stt, "azure", SWEEP_MODEL)
        for i in range(WARMUPS):
            record(
                await trial(db, phone, marks, uids[i]) | {"kind": "sweep", "warmup": True, "stt": stt, "label": label}
            )
        for offset in OFFSETS:
            for i in range(SWEEP_RUNS):
                row = await trial(db, phone, marks, uids[i], at_ms=offset)
                record(
                    row
                    | {
                        "kind": "sweep",
                        "stt": stt,
                        "tts": "azure",
                        "model": SWEEP_MODEL,
                        "offset_ms": offset,
                        "label": label,
                    }
                )


async def run(db, setup: Setup, phone: str, marks: Marks, label: str, runs: int, warmups: int, passes: int) -> None:
    """Every cell, `runs` measured trials per pass after `warmups`; pass 2 takes the models in reverse order."""
    order = [m for m in ("opus", "haiku") if m in MODELS]
    rng = random.Random(label)
    for pass_no, models in enumerate((order, order[::-1])[:passes], 1):
        for model in models:
            voice = [(s, t) for s, t, m in cells() if m == model]
            rng.shuffle(voice)
            for stt, tts in voice:
                await setup.apply(stt, tts, model)
                uids = list(SENTENCES)
                rng.shuffle(uids)
                for i in range(warmups + runs):
                    row = await trial(db, phone, marks, uids[i % len(uids)])
                    record(
                        row
                        | {
                            "kind": "run",
                            "warmup": i < warmups,
                            "stt": stt,
                            "tts": tts,
                            "model": model,
                            "pass": pass_no,
                            "label": label,
                        }
                    )


async def main(mode: str) -> None:
    from clark.common.config import Config
    from clark.kernel.db import Db

    db = await Db.connect(Config.load(), "bench")
    phones = [d for d in await db.select("devices", order="name") if d["platform"] == "android"]
    if len(phones) != 1:
        raise SystemExit(f"Expected one Android device in Clark, found {len(phones)}.")
    phone = phones[0]["id"]
    prepare(await pool_value(db, "elevenlabs"))
    setup = Setup(db)
    await setup.load()
    label = time.strftime("%Y%m%dT%H%M%S")
    adb("shell", "svc", "power", "stayon", "usb")
    adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
    marks = Marks()
    bench_broadcast(on=True)
    try:
        await end_talk(db, phone, marks)
        marks.clear()
        adb("shell", "input", "keyevent", KEY)
        if marks.wait("shown", 10) is None:
            raise SystemExit(
                f"adb's {KEY} did not reach Clark's assistant session: is Clark the phone's digital "
                "assistant? Another key: set CLARK_BENCH_KEY (e.g. KEYCODE_VOICE_ASSIST)."
            )
        if mode in ("sweep", "all"):
            await sweep(db, setup, phone, marks, label)
        if mode in ("run", "all", "pilot"):
            pilot = mode == "pilot"  # every cell once, after one warm-up: the plumbing, not the numbers
            await run(db, setup, phone, marks, label, 1 if pilot else RUNS, 1 if pilot else WARMUPS, 1 if pilot else 2)
    finally:
        with contextlib.suppress(Exception):
            await end_talk(db, phone, marks)
        await setup.restore()
        with contextlib.suppress(Exception):
            bench_broadcast(on=False)
            adb("shell", "svc", "power", "stayon", "false")
        marks.close()
        print("The voice lists and Core's model are back as they were.")
    print_summary(label)


def print_summary(label: str | None = None) -> None:
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()] if RESULTS.exists() else []
    if label is None and rows:
        label = rows[-1]["label"]
    rows = [r for r in rows if r.get("label") == label]
    print(f"Run {label}: press = gesture to STT ready, answer = speech end to first sound (ms, p50 / p90).")
    for key, s in sorted(summarize(rows).items()):
        print(
            f"{key}: n={s['n']} press {s['press_ms']['p50']}/{s['press_ms']['p90']}"
            f"  answer {s['answer_ms']['p50']}/{s['answer_ms']['p90']}  cer {s['cer']}"
        )
    sweeps: dict[tuple, list[float]] = {}
    for r in rows:
        if r.get("kind") == "sweep" and not r.get("warmup") and r.get("ok"):
            sweeps.setdefault((r["stt"], r["offset_ms"]), []).append(r["cer"])
    for (stt, offset), errors in sorted(sweeps.items()):
        print(f"sweep {stt} +{offset} ms: n={len(errors)} mean cer {sum(errors) / len(errors):.3f}")
    failed = [r for r in rows if not r.get("ok")]
    if failed:
        print(f"{len(failed)} failed trials: " + ", ".join(sorted({r.get("error", "?") for r in failed})))


def entry(argv: list[str]) -> int:
    mode = argv[0] if argv else "all"
    if mode == "demo":
        demo()
        return 0
    if mode == "summary":
        print_summary(argv[1] if len(argv) > 1 else None)
        return 0
    if mode not in ("pilot", "sweep", "run", "all"):
        print("usage: voice_bench.py [pilot|sweep|run|all|summary [LABEL]|demo]")
        return 2
    if not Path(ADB).exists():
        print(f"adb was not found at {ADB}. Install Android SDK Platform-Tools.")
        return 1
    if (n := len(re.findall(r"\tdevice$", adb("devices"), re.MULTILINE))) != 1:
        print(f"Expected exactly one phone ready for adb, found {n}.")
        return 1
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        with LOCK.open("x") as f:
            f.write(f"voice-bench {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    except FileExistsError:
        print(f"{LOCK} exists: another measurement runs. If none does (a closed window left it), delete that file.")
        return 1
    try:
        asyncio.run(main(mode))
    finally:
        with contextlib.suppress(OSError):
            LOCK.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(entry(sys.argv[1:]))
