import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("device_bench", Path(__file__).parents[2] / "bench" / "device_bench.py")


def load():
    assert SPEC and SPEC.loader
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    return module


def line(scenario, mode, wall, ok=True):
    return {
        "label": "before",
        "scenario": scenario,
        "mode": mode,
        "ok": ok,
        "wall_ms": wall,
        "steps": 1,
        "observe_ms": 1,
        "act_ms": 2,
        "link_ms": 3,
        "model_ms": 4,
    }


def test_summarize_p50_p90_per_scenario_and_mode():
    bench = load()
    lines = [line("W1", "model", w) for w in (300, 100, 200)] + [line("W1", "replay", w) for w in (30, 10, 20)]
    out = bench.summarize(lines)
    assert out["W1/model"]["wall_ms"] == {"p50": 200, "p90": 300}  # nearest rank: ceil(p * n)
    assert out["W1/replay"]["wall_ms"] == {"p50": 20, "p90": 30}
    assert out["W1/replay"]["runs"] == 3 and out["W1/replay"]["ok"] == 3


def test_summarize_times_cover_ok_runs_only():
    bench = load()
    out = bench.summarize([line("A1", "model", 50, ok=False)])
    assert out["A1/model"] == {"runs": 1, "ok": 0}  # no ok run: no times
    lines = [line("W2", "replay", 5, ok=False), line("W2", "replay", 40), line("W2", "replay", 60)]
    out = bench.summarize(lines)
    assert out["W2/replay"]["runs"] == 3 and out["W2/replay"]["ok"] == 2
    assert out["W2/replay"]["wall_ms"] == {"p50": 40, "p90": 60}  # the failed 5 ms run is not a time


def test_checks_read_the_effect_and_unverifiable_is_none():
    bench = load()
    by_id = {s.id: s for s in bench.SCENARIOS}
    assert by_id["A1"].check("Outcome: done.\nsome text") is None and by_id["W5"].check("x") is None
    assert by_id["W2"].check("Outcome: done.\nThe result is 7,006,652") is True
    assert by_id["W2"].check("Outcome: done.\n7006651") is False
    assert by_id["A3"].check("Outcome: done.\n7006652") is True


async def test_a_raising_run_is_recorded_and_the_bench_goes_on(monkeypatch):
    bench = load()

    async def boom(*_args):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(bench, "_one", boom)
    got = await bench.guarded(None, None, None, bench.SCENARIOS[0], {}, "model", "before")
    assert got["ok"] is False and got["error"] == "RuntimeError" and "secret" not in str(got)


def test_summarize_unverified_has_its_own_times_and_skipped_changed_runs_are_left_out():
    bench = load()
    lines = [line("A1", "model", w) | {"ok": False, "unverified": True} for w in (10, 20, 30)]
    lines += [line("A1", "model", 999, ok=False)]  # outcome not done: in no time
    out = bench.summarize(lines)["A1/model"]
    assert out["runs"] == 4 and out["ok"] == 0 and "wall_ms" not in out
    assert out["unverified"]["count"] == 3 and out["unverified"]["wall_ms"] == {"p50": 20, "p90": 30}
    lines = [line("A1", "changed", 5) | {"changed_applied": False}, line("A1", "changed", 40)]
    out = bench.summarize(lines)["A1/changed"]
    assert out["skipped"] == 1 and out["runs"] == 1 and out["wall_ms"] == {"p50": 40, "p90": 40}
