"""`clark stats [--hours N]`: what Clark did in the last N hours, read from the process logs and the ledger tables.
Counts, times, names of tools, models and exception types only: never a message, an argument or a result. Writes
nothing."""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta

from clark.common import logs
from clark.kernel.db import Db

LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ ([A-Z]+) (\S+?)(?: run=(\S+))?: (.*)")
MODEL_CALL = re.compile(r"model call (\S+) took ([\d.]+) s")
MODEL_FAILED = re.compile(r"(.+?) failed \((\w+)\) until ")
EXITED = re.compile(r"(\S+) exited with code (\S+)")
HUNG = re.compile(r"(\S+): .*beat stale; restarting it")
TOOLS = "id,tool,started_at,finished_at,ok:outcome->ok,state:outcome->>state"


def entries(since: datetime) -> Iterator[tuple[str, datetime, str, str, str, list[str]]]:
    """(process, time, level, logger, text, the lines under it) of every log line since then, each file's in order. A
    process is its log file's name (`agent-core`)."""
    for path in sorted(logs.LOG_DIR.glob("*.log*")):
        if path.stat().st_mtime < since.timestamp():
            continue
        entry = None
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if found := LINE.match(line):
                    if entry:
                        yield entry
                    at = datetime.strptime(found[1], "%Y-%m-%d %H:%M:%S")
                    entry = (path.name.split(".log")[0], at, found[2], found[3], found[5], []) if at >= since else None
                elif entry:
                    entry[5].append(line.rstrip())
        if entry:
            yield entry


def spread(seconds: list[float]) -> str:
    """Nearest-rank percentiles."""
    ranked = sorted(seconds)
    p50, p95 = (ranked[math.ceil(q * len(ranked)) - 1] for q in (0.5, 0.95))
    return f"p50 {p50:.1f} s, p95 {p95:.1f} s"


def from_logs(since: datetime) -> list[str]:
    runs = failed = 0
    models: dict[str, list[float]] = defaultdict(list)
    refused, restarts, hung = Counter(), defaultdict(Counter), Counter()
    crashes: dict[str, tuple[datetime, str]] = {}
    for process, at, level, logger, text, under in entries(since):
        if logger == "clark.agent.run.task_run":
            runs += text.startswith("run started ")
            failed += level == "ERROR" and text.startswith("run of tasks ")
        elif logger == "clark.providers.base":
            if found := MODEL_CALL.match(text):
                models[found[1]].append(float(found[2]))
            elif found := MODEL_FAILED.match(text):
                refused[found[2]] += 1
        elif logger == "clark.supervisor.runner":
            if found := EXITED.match(text):
                restarts[found[1]][found[2]] += 1
            elif found := HUNG.match(text):
                hung[found[1]] += 1
        elif logger == "clark.unhandled" and (process not in crashes or at >= crashes[process][0]):
            crashes[process] = (
                at,
                f"{text}: {under[-1] if under else '?'}",
            )  # the outline ends with the exception's type
    out = [f"Runs: {runs} started, {failed} failed", "Model calls:"]
    out += [f"  {name}: {len(took)}, {spread(took)}" for name, took in sorted(models.items())] or ["  none"]
    out += [f"  failed, {kind}: {n}" for kind, n in sorted(refused.items())]
    out.append("Process restarts (exit code x times):")
    for name in sorted({*restarts, *hung}):
        codes = ", ".join(f"{code} x {n}" for code, n in sorted(restarts[name].items()))
        out.append(f"  {name}: {codes or 'none'}" + (f"; killed as hung {hung[name]}" if hung[name] else ""))
    out += [] if restarts or hung else ["  none"]
    out.append("Last unhandled exception:")
    out += [f"  {name}: {at} {what}" for name, (at, what) in sorted(crashes.items())] or ["  none"]
    return out


async def from_database(db: Db, since: datetime) -> list[str]:
    tasks = Counter(
        t["state"] for t in await db.select("tasks", columns="id,state", gt={"closed_at": since.isoformat()})
    )
    calls = await db.select("tool_calls", columns=TOOLS, gt={"started_at": since.isoformat()})
    took: dict[str, list[float]] = defaultdict(list)
    failed = Counter(c["tool"] for c in calls if c["ok"] is False)
    unfinished = 0  # running now, or its process died: when it ended is not known
    for c in calls:
        if c["finished_at"] is None or c["state"] == "outcome_unknown":
            unfinished += 1
            continue
        ran = datetime.fromisoformat(c["finished_at"]) - datetime.fromisoformat(c["started_at"])
        took[c["tool"]].append(ran.total_seconds())
    out = [f"Tasks closed: {tasks['done']} done, {tasks['failed']} failed", "Tool calls:"]
    if took:
        out.append(f"  all: {sum(map(len, took.values()))}, {spread([s for v in took.values() for s in v])}")
    for tool, seconds in sorted(took.items(), key=lambda kv: -len(kv[1])):
        out.append(f"  {tool}: {len(seconds)}, {spread(seconds)}, {failed[tool]} failed")
    return [*out, f"  without a known end: {unfinished}"]


async def report(connect, hours: float) -> list[str]:
    """`connect` gives the Db; without a database the logs alone are told."""
    since = datetime.now().astimezone() - timedelta(hours=hours)
    out = [f"Clark since {since:%Y-%m-%d %H:%M}", *from_logs(since.replace(tzinfo=None))]
    try:
        return out + await from_database(await connect(), since)
    except Exception as e:  # noqa: BLE001 - the logs are what is left when the database is down
        return [*out, f"Tasks and tool calls: the database does not answer ({type(e).__name__})"]
