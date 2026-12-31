"""Two sources of the same minutes, and when a run past a trigger's threshold began."""

from datetime import UTC, datetime, timedelta

from clark.kernel.health import load, merged, run_start

T0 = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)


def row(minute, value, kind="heart_rate", source="watch", length=5):
    return {
        "kind": kind,
        "start_at": T0 + timedelta(minutes=minute),
        "end_at": T0 + timedelta(minutes=minute + length),
        "value": value,
        "low": None,
        "high": None,
        "source": source,
    }


def test_two_sources_count_once():
    both = [row(0, 70), row(0, 72, source="health_connect"), row(5, 75)]
    assert [r["value"] for r in merged(both)] == [r["value"] for r in merged(both[::-1])] == [72, 75]
    steps = [row(0, 900, "steps"), row(0, 800, "steps", "health_connect")]
    assert [r["value"] for r in merged(steps)] == [r["value"] for r in merged(steps[::-1])] == [900]


async def test_load_reads_no_device_text():
    class Db:
        async def select(self, table, *, columns, gt, **eq):
            assert (table, eq, gt) == ("health_samples", {"kind": "steps"}, {"start_at": T0.isoformat()})
            assert "external_id" not in columns and "*" not in columns
            return [{**row(5, 1), "start_at": "2026-12-24T17:05:00+09:00", "end_at": "2026-12-24T08:10:00+00:00"}]

    (got,) = await load(Db(), "steps", T0)
    assert got["start_at"] == T0 + timedelta(minutes=5) and got["end_at"] == T0 + timedelta(minutes=10)


def test_a_run_starts_at_the_crossing():
    above = {"kind": "heart_rate", "above": 120}
    assert run_start([row(0, 90), row(5, 130), row(10, 135)], above) == T0 + timedelta(minutes=5)
    assert run_start([row(0, 130), row(5, 135)], above) is None  # what came before is unknown: no event
    assert run_start([row(0, 90), row(5, 130), row(10, 100)], above) is None
    assert run_start([row(0, 90), row(5, 130), row(10, 100), row(15, 140)], above) == T0 + timedelta(minutes=15)
    assert run_start([row(0, 90), row(5, 120)], above) is None  # at the threshold is not past it
    assert run_start([row(0, 60), row(5, 40)], {"kind": "heart_rate", "below": 50}) == T0 + timedelta(minutes=5)
    assert run_start([], above) is run_start([], {"kind": "steps", "above": 1}) is None


def test_for_minutes_never_spans_a_gap():
    spec = {"kind": "heart_rate", "above": 120, "for_minutes": 10}
    rows = [row(0, 90), row(5, 130), row(300, 130)]
    assert run_start(rows, spec) == T0 + timedelta(minutes=300)
    assert run_start(rows[1:], spec) is None  # the reading before the run slid out of the window: not a new run


def test_steps_count_from_midnight_and_sleep_is_a_state():
    assert run_start([row(0, 12000, "steps")], {"kind": "steps", "above": 10000}) == T0
    asleep = [row(0, 0, "asleep"), row(60, 1, "asleep")]
    assert run_start(asleep, {"kind": "sleep", "value": "asleep"}) == T0 + timedelta(minutes=60)
    assert run_start(asleep, {"kind": "sleep", "value": "awake"}) is None
