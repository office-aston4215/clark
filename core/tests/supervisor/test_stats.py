"""`clark stats`: counts and times out of real log lines and ledger rows, and nothing of what was said."""

import logging
from datetime import datetime, timedelta

import pytest

from clark.common import logs
from clark.kernel.tool_result import failure
from clark.providers.base import NoEvents, Usage, _Marked
from clark.supervisor import cli, stats

SECRET = "hunter2-body"


def write(name: str, *lines: str) -> None:
    logs.LOG_DIR.mkdir(exist_ok=True)
    (logs.LOG_DIR / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def stamp(minutes_ago: float) -> str:
    return (datetime.now() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S,123")


async def no_database():
    raise OSError(SECRET)


async def test_the_logs_give_runs_models_restarts_and_the_last_crash():
    runs, base, sup = "clark.agent.run.task_run run=r1", "clark.providers.base run=r1", "clark.supervisor.runner"
    write("agent-core.log.1", f"{stamp(3000)} INFO {runs}: run started for tasks old")
    write(
        "agent-core.log",
        f"{stamp(3000)} CRITICAL clark.unhandled: the process ends on an exception",
        "builtins.OldError",
        *(f"{stamp(9)} INFO {runs}: run started for tasks t{i}" for i in range(2)),
        f"{stamp(8)} ERROR {runs}: run of tasks ['t1'] failed",
        f"RuntimeError: {SECRET}",
        *(f"{stamp(7)} INFO {base}: model call anthropic/claude-x took {s}.00 s" for s in range(1, 21)),
        f"{stamp(6)} WARNING {base}: anthropic key '{SECRET}' failed (LimitError) until None: {SECRET}",
        f"{stamp(5)} CRITICAL clark.unhandled: the process ends on an exception",
        '  File "a.py", line 3, in main',
        "builtins.ValueError",
    )
    write(
        "supervisor.log",
        f"{stamp(4)} WARNING {sup}: agent:core exited with code 1",
        f"{stamp(4)} WARNING {sup}: agent:core: process beat stale; restarting it",
        f"{stamp(3)} WARNING {sup}: agent:core exited with code 1",
    )
    text = "\n".join(await stats.report(no_database, 24))
    assert "Runs: 2 started, 1 failed" in text
    assert "anthropic/claude-x: 20, p50 10.0 s, p95 19.0 s" in text and "failed, LimitError: 1" in text
    assert "agent:core: 1 x 2; killed as hung 1" in text
    assert "agent-core: " in text and "ValueError" in text and "OldError" not in text
    assert "does not answer (OSError)" in text and SECRET not in text


async def test_the_ledger_gives_tasks_and_tool_times():
    at = datetime.now().astimezone()

    def call(tool, seconds, ok=True, state=None):
        end = None if seconds is None else (at + timedelta(seconds=seconds)).isoformat()
        return {"tool": tool, "started_at": at.isoformat(), "finished_at": end, "ok": ok, "state": state}

    class FakeDb:
        async def select(self, table, *, columns, gt):
            assert "outcome," not in columns and "title" not in columns  # no text is read at all
            if table == "tasks":
                return [{"state": "done"}, {"state": "failed"}, {"state": "done"}]
            unknown = call("bash", 900, None, "outcome_unknown")
            return [call("bash", 1), call("bash", 3, ok=False), call("web", 2), call("web", None, None), unknown]

    text = "\n".join(await stats.from_database(FakeDb(), at))  # pyright: ignore[reportArgumentType]
    assert "Tasks closed: 2 done, 1 failed" in text and "all: 3, p50 2.0 s, p95 3.0 s" in text
    assert "bash: 2, p50 1.0 s, p95 3.0 s, 1 failed" in text and "without a known end: 2" in text


async def test_a_model_calls_time_is_without_the_tools(monkeypatch, caplog):
    """Two tools at once count once; the line is the one `stats` reads."""
    now = [0.0]
    monkeypatch.setattr("clark.providers.base.time.monotonic", lambda: now[0])
    marked = _Marked(NoEvents())
    with caplog.at_level(logging.INFO, logger="clark.providers.base"):
        now[0] = 2
        await marked.started("a", "bash", {})
        now[0] = 3
        await marked.started("b", "web", {})
        now[0] = 10
        await marked.finished("a", "bash", failure("x", "x"))
        now[0] = 12
        await marked.finished("b", "web", failure("x", "x"))
        now[0] = 13
        await marked.usage("anthropic", "m", Usage(1, 1, 0, 0))
        now[0] = 17
        await marked.usage("anthropic", "m", Usage(1, 1, 0, 0))
    assert [m[2] for r in caplog.records if (m := stats.MODEL_CALL.match(r.getMessage()))] == ["3.00", "4.00"]


def test_the_command_prints_it(monkeypatch, capsys):
    monkeypatch.setattr(cli.Config, "load", classmethod(lambda cls: (_ for _ in ()).throw(OSError())))
    assert cli.main(["stats", "--hours", "1"]) == 0
    out = capsys.readouterr().out
    assert "Runs: 0 started" in out and "does not answer" in out


@pytest.mark.db
async def test_the_ledger_query_is_one_the_database_takes(db):
    core, since = await db.core(), datetime.fromisoformat(await db.rpc("db_now")) - timedelta(seconds=1)
    session = await db.insert(
        "sessions", {"agent_id": core["id"], "provider": "fake", "model": "m", "state": "ended", "ended_at": "now"}
    )
    try:
        row = {"session_id": session["id"], "tool": "t_stats", "effect": False, "started_at": "now"}
        for outcome in (failure(SECRET, "x").details(), {"state": "outcome_unknown"}):
            await db.insert("tool_calls", {**row, "finished_at": "now", "outcome": outcome})
        text = "\n".join(await stats.from_database(db, since))
    finally:
        await db.delete("tool_calls", session_id=session["id"])
        await db.delete("sessions", id=session["id"])
    assert "t_stats: 1, p50 0.0 s, p95 0.0 s, 1 failed" in text and SECRET not in text
