"""Latency of Computer Use and Phone Use (docs/research/computer-use.md section 3, scenarios W1-W5 and A1-A5).

Owner-run: uv run python -X utf8 bench/device_bench.py before|after [--only W1,A3]
(Core's models, through clark.agent.tools.device).
Each scenario: 10 runs with the model (its recipe `bench-<id>` cleared first), 10 replayed, 3 replayed with the screen
changed. One JSON line per run goes to bench/device-results.jsonl; p50/p90 per scenario and mode are printed, over the
ok runs only. A run is ok only when its check read the intended effect back; a scenario whose effect cannot be read
back is recorded `unverified` and not ok.
The bench creates and removes only its own rows: a disabled Agent `bench-device-<pid>` (its tasks and sessions go with
it, the sessions are read first) and the recipes named `bench-<id>`. Its audit rows carry actor `bench`.
It opens its own app windows and closes only the processes it started (never one that was already running).
It holds .superpowers/bench.lock like the voice demo.
"""

import asyncio
import contextlib
import csv
import ctypes
import functools
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).parent
RESULTS = HERE / "device-results.jsonl"
LOCK = Path(os.environ.get("CLARK_BENCH_LOCK", r"D:\projects\clark\.superpowers\bench.lock"))
MODEL_RUNS, REPLAY_RUNS, CHANGED_RUNS = 10, 10, 3
TIMES = ("wall_ms", "observe_ms", "act_ms", "link_ms", "model_ms")
TEXT = "Clark bench line one\nClark bench line two"
PRODUCT = re.compile(r"7,?006,?652")  # 1234 x 5678


def _rank(values: list[int], p: float) -> int:
    """Nearest rank, as `voice.stats` (Settings → Voice)."""
    return sorted(values)[math.ceil(p * len(values)) - 1]


def summarize(lines: list[dict]) -> dict[str, dict]:
    """`"W1/model"` -> runs, ok count and p50/p90 of every time over the ok runs (none when no run was ok). The
    `unverified` runs (done, effect not readable from the PC) have their own count and times; runs of a changed screen
    that was not changed are `skipped` and in no other number."""
    groups: dict[str, list[dict]] = {}
    for r in lines:
        groups.setdefault(f"{r['scenario']}/{r['mode']}", []).append(r)
    out = {}
    for key, every in groups.items():
        rs = [r for r in every if r.get("changed_applied") is not False]
        good, unverified = [r for r in rs if r["ok"]], [r for r in rs if r.get("unverified")]
        out[key] = {"runs": len(rs), "ok": len(good)}
        if len(rs) < len(every):
            out[key]["skipped"] = len(every) - len(rs)
        if good:
            out[key] |= _times(good)
        if unverified:
            out[key]["unverified"] = {"count": len(unverified)} | _times(unverified)
    return out


def _times(rs: list[dict]) -> dict:
    return {t: {"p50": _rank([r[t] for r in rs], 0.5), "p90": _rank([r[t] for r in rs], 0.9)} for t in TIMES}


@dataclass
class Scenario:
    id: str
    platform: str
    goal: str
    images: tuple[str, ...]  # the app processes the run may open; the bench closes the ones it started
    prepare: Callable[[], None]  # removes the last run's files
    check: Callable[[str], bool | None]  # True: the effect was read back; False: it is wrong; None: cannot be read


def _pids(image: str) -> set[int]:
    done = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=False
    )
    rows = csv.reader(io.StringIO(done.stdout))
    return {int(r[1]) for r in rows if len(r) > 1 and r[0].lower() == image.lower() and r[1].isdigit()}


def _snapshot(images: tuple[str, ...]) -> dict[str, set[int]]:
    return {i: _pids(i) for i in images}


def _close_new(before: dict[str, set[int]]) -> None:
    """Kill only the processes that were not running when the snapshot was taken (the owner's apps stay)."""
    for image, old in before.items():
        for pid in _pids(image) - old:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)


def _no_files(*names: str) -> Callable[[], None]:
    def prepare() -> None:
        for name in names:
            (HERE / name).unlink(missing_ok=True)
            shutil.rmtree(HERE / name, ignore_errors=True)

    return prepare


def _w1_check(_: str) -> bool:
    path = HERE / "w1.txt"
    return path.exists() and path.read_text(encoding="utf-8", errors="replace").split() == TEXT.split()


def _w3_check(_: str) -> bool:
    return (HERE / "w3-done").is_dir() and not (HERE / "w3").exists()


def _w4_check(text: str) -> bool:
    scale = ctypes.windll.shcore.GetScaleFactorForDevice(0)  # the primary display's scale in percent
    return str(scale) in re.findall(r"(\d+)\s*%", text)


def _product(text: str) -> bool:
    return bool(PRODUCT.search(text))


def _unverifiable(_: str) -> None:
    return None


def _android_home() -> None:
    """Best effort: without adb the owner leaves the phone on its home screen."""
    if shutil.which("adb"):
        subprocess.run(["adb", "shell", "input", "keyevent", "KEYCODE_HOME"], capture_output=True, check=False)


# Notepad is in every Windows scenario's images: a "changed" run opens one in front.
WIN = ("notepad.exe",)
SCENARIOS = [
    Scenario(
        "W1",
        "windows",
        f"Open Notepad, type exactly these two lines, and save the file as {HERE / 'w1.txt'}:\n{TEXT}",
        WIN,
        _no_files("w1.txt"),
        _w1_check,
    ),
    Scenario(
        "W2",
        "windows",
        "Open Calculator, compute 1234 x 5678 and tell me the result.",
        (*WIN, "CalculatorApp.exe"),
        lambda: None,
        _product,
    ),
    Scenario(
        "W3",
        "windows",
        f"In File Explorer open {HERE}, create a folder named w3 and rename it w3-done.",
        WIN,
        _no_files("w3", "w3-done"),
        _w3_check,
    ),
    Scenario(
        "W4",
        "windows",
        "Open Settings, go to System > Display and tell me the scale value. Change nothing.",
        (*WIN, "SystemSettings.exe"),
        lambda: None,
        _w4_check,
    ),
    # ponytail: W5, A1, A2, A4 and A5 cannot be read back from here (a drawing, the phone's screen); recorded unverified
    Scenario(
        "W5",
        "windows",
        "Open Paint and draw one straight line on the canvas from one point to another.",
        (*WIN, "mspaint.exe"),
        lambda: None,
        _unverifiable,
    ),
    Scenario(
        "A1",
        "android",
        "Open Settings > Wi-Fi and tell me the name of the connected network.",
        (),
        _android_home,
        _unverifiable,
    ),
    Scenario(
        "A2", "android", "In the Clock app start a 1 minute timer, then cancel it.", (), _android_home, _unverifiable
    ),
    Scenario(
        "A3", "android", "Open Calculator, compute 1234 x 5678 and tell me the result.", (), _android_home, _product
    ),
    Scenario(
        "A4",
        "android",
        "In Samsung Notes create a note with the text 'Clark bench', then delete the note.",
        (),
        _android_home,
        _unverifiable,
    ),
    Scenario(
        "A5",
        "android",
        "In Chrome search for the word 'aurora' and tell me the title of the first result.",
        (),
        _android_home,
        _unverifiable,
    ),
]


def _change(platform: str) -> bool:
    """A screen unlike the recorded one: a blank Notepad in front (Windows), the Settings app (phone, with adb).
    Whether the screen was changed."""
    if platform == "windows":
        subprocess.Popen(["notepad.exe"])
    elif shutil.which("adb"):
        subprocess.run(
            ["adb", "shell", "am", "start", "-a", "android.settings.SETTINGS"], capture_output=True, check=False
        )
    else:
        return False
    time.sleep(1.5)
    return True


class _Ctx:
    """The executor's conversation as the device tools use it; no turn can be cancelled here, so the work runs
    inline."""

    def __init__(self, db, chain, task: dict):
        self.db, self.model_chain, self._task = db, chain, task

    def task_id(self) -> str:
        return self._task["id"]

    async def device_run(self, coro, args: dict) -> str:
        return await coro


async def _one(db, chain, agent: dict, sc: Scenario, device: dict, mode: str, label: str) -> dict:
    from clark.agent.tools.device import device_tools

    name = f"bench-{sc.id}"
    sc.prepare()
    before = _snapshot(sc.images)
    task = None
    try:
        applied = _change(sc.platform) if mode == "changed" else None
        if mode == "model":  # only the bench's own recipe is cleared
            await db.delete("device_recipes", platform=sc.platform, name=name)
        goal = sc.goal + (f"\nWhen done, keep a recipe named {name}." if mode == "model" else "")
        args = {"device": device["id"], "goal": goal} | ({} if mode == "model" else {"recipe": name})
        task = await db.insert("tasks", {"agent_id": agent["id"], "title": f"bench {sc.id} {mode}", "state": "running"})
        (tool,) = (t for t in device_tools(agent, _Ctx(db, chain, task)) if t.name == "device_task")
        start = time.perf_counter()
        text = (await tool.handler(args)).text
        wall = round((time.perf_counter() - start) * 1000)
        sessions = await db.select("device_sessions", task_id=task["id"])
        effect = sc.check(text) if text.startswith("Outcome: done.") else False
    finally:
        if task:
            await db.delete("tasks", id=task["id"])
        _close_new(before)
    steps = sessions[-1]["steps"] if sessions else []
    total = {k: sum(s.get(k, 0) for s in steps) for k in TIMES[1:]}
    outcome = text.split("\n", 1)[0].removeprefix("Outcome: ").rstrip(".")  # the kind only, never the result text
    out = {
        "label": label,
        "scenario": sc.id,
        "mode": mode,
        "ok": effect is True,
        "outcome": outcome,
        "wall_ms": wall,
        "steps": len(steps),
        **total,
    }
    if effect is None:
        out["unverified"] = True
    if applied is False:
        out["changed_applied"] = False  # the numbers are a plain replay's
    return out


async def guarded(db, chain, agent, sc: Scenario, device: dict, mode: str, label: str) -> dict:
    """One run; an exception is a failed run (its type only, never its text) and the bench goes on."""
    try:
        return await _one(db, chain, agent, sc, device, mode, label)
    except Exception as e:  # noqa: BLE001 - a failed run is data, the bench goes on
        return {
            "label": label,
            "scenario": sc.id,
            "mode": mode,
            "ok": False,
            "wall_ms": 0,
            "steps": 0,
            **dict.fromkeys(TIMES[1:], 0),
            "error": type(e).__name__,
        }


async def run(label: str, only: set[str]) -> None:
    from clark.agent.tools.device import _is_main
    from clark.common.config import Config
    from clark.kernel.db import Db
    from clark.kernel.keys import KeyStore
    from clark.kernel.proc import _heartbeat, agent_workspace
    from clark.providers.base import ModelChain
    from clark.providers.factory import default_factory

    db = await Db.connect(Config.load(), "bench")
    core = await db.core()
    rows = await db.select("devices", order="name")
    devices: dict[str, dict] = {}
    for d in rows:  # by name order: the first device of a platform, the same one every run
        devices.setdefault(d["platform"], d)
    for d in rows:  # the Windows device this PC's own app serves is the Main Computer
        if d["platform"] == "windows" and await _is_main(d):
            devices["windows"] = d
    for platform, d in devices.items():
        print(f"{platform}: driving device {d['name']}")
        # A take-back hold moves with every input of the owner (device_link `_state_changed`), so the owner typing this
        # command would keep it running: starting the bench is the owner handing the devices over.
        await db.update("devices", {"owner_until": None}, id=d["id"])
    chain = ModelChain(
        core["model"], functools.partial(default_factory, workspace=agent_workspace(core)), keys=KeyStore(db), db=db
    )
    row = {
        "slug": f"bench-device-{os.getpid()}",
        "name": "Device bench",
        "enabled": False,
        "permissions": {"devices": [d["id"] for d in devices.values()]},
    }
    agent = await db.insert("agents", row)
    # The Supervisor closes `abandoned` every device session whose Agent's process does not beat (sweep_devices).
    beat = asyncio.create_task(_heartbeat(db, f"agent:{row['slug']}"))
    lines: list[dict] = []
    try:
        for sc in (s for s in SCENARIOS if not only or s.id in only):
            if (device := devices.get(sc.platform)) is None:
                print(f"{sc.id}: no {sc.platform} device; skipped")
                continue
            for mode, count in (("model", MODEL_RUNS), ("replay", REPLAY_RUNS), ("changed", CHANGED_RUNS)):
                for _ in range(count):
                    result = await guarded(db, chain, agent, sc, device, mode, label)
                    lines.append(result)
                    with RESULTS.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(result) + "\n")
                    note = "ok" if result["ok"] else "unverified" if result.get("unverified") else "FAILED"
                    print(sc.id, mode, note, result["wall_ms"], "ms", result.get("error", ""), flush=True)
    finally:
        beat.cancel()
        await db.delete("heartbeats", kind="process", id=f"agent:{row['slug']}")
        await db.delete("agents", id=agent["id"])  # its tasks and sessions go with it
    for key, s in sorted(summarize(lines).items()):
        skipped = f", {s['skipped']} skipped (screen not changed)" if "skipped" in s else ""
        print(
            f"{key}: {s['ok']}/{s['runs']} ok{skipped}"
            + "".join(f"  {t[:-3]} p50={s[t]['p50']} p90={s[t]['p90']}" for t in TIMES if t in s)
        )
        if u := s.get("unverified"):
            print(
                f"{key} unverified: {u['count']} runs"
                + "".join(f"  {t[:-3]} p50={u[t]['p50']} p90={u[t]['p90']}" for t in TIMES)
            )


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("before", "after"):
        print("usage: device_bench.py before|after [--only W1,A3]")
        return 2
    only = set(argv[2].split(",")) if len(argv) > 2 and argv[1] == "--only" else set()
    if unknown := only - {s.id for s in SCENARIOS}:
        print(f"Unknown scenario ids: {', '.join(sorted(unknown))}. Known: {', '.join(s.id for s in SCENARIOS)}.")
        return 2
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        with LOCK.open("x") as f:
            f.write(f"device-bench {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    except FileExistsError:
        print(f"{LOCK} exists: another measurement runs. If none does (a closed window left it), delete that file.")
        return 1
    try:
        asyncio.run(run(argv[0], only))
    finally:
        with contextlib.suppress(OSError):
            LOCK.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
