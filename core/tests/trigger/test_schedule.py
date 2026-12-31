from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from clark.trigger.schedule import body, due, next_slot

SEOUL = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")


def test_due_missed_slots_listed_once():
    spec = {"cron": "0 * * * *", "timezone": "Asia/Seoul"}
    now = datetime(2026, 12, 9, 12, 30, tzinfo=SEOUL)
    slots, cursor = due(spec, {"last_slot": (now - timedelta(hours=3)).isoformat()}, now)
    assert [s.hour for s in slots] == [10, 11, 12]
    assert all(s.tzinfo == SEOUL for s in slots)
    assert cursor == {"last_slot": slots[-1].isoformat()}
    assert due(spec, cursor, now) == ([], cursor)
    assert body("abc", slots).splitlines() == [
        "Schedule abc: 3 runs missed while Clark was not running",
        *(s.isoformat() for s in slots),
    ]
    assert body("abc", slots[:1]) == f"Schedule abc: {slots[0].isoformat()}"


def test_due_dst_gap():
    # 2027-03-14 02:30 does not exist in New York: that day still has exactly one run, at a real time.
    spec = {"cron": "30 2 * * *", "timezone": "America/New_York"}
    start = datetime(2027, 3, 12, 12, tzinfo=NY)
    slots, _ = due(spec, {"last_slot": start.isoformat()}, datetime(2027, 3, 16, 12, tzinfo=NY))
    assert [s.day for s in slots] == [13, 14, 15, 16]
    assert all(s == s.astimezone(UTC).astimezone(NY) for s in slots)


def test_at_fires_once():
    at = datetime(2026, 12, 9, 9, tzinfo=SEOUL)
    spec = {"at": at.isoformat(), "timezone": "Asia/Seoul"}
    assert due(spec, {}, at - timedelta(seconds=1)) == ([], {})
    assert next_slot(spec, {}) == at
    slots, cursor = due(spec, {}, at)
    assert slots == [at] and cursor == {"done": True}
    assert due(spec, cursor, at + timedelta(days=1)) == ([], cursor)
    assert next_slot(spec, cursor) is None
    # R3: an `at` already past when the trigger was created still fires once.
    late = {"last_slot": (at + timedelta(hours=1)).isoformat()}
    assert due(spec, late, at + timedelta(hours=2))[0] == [at]


def test_new_schedule_does_not_fire_past():
    spec = {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}
    created = datetime(2026, 12, 9, 10, tzinfo=SEOUL)
    cursor = {"last_slot": created.isoformat()}
    assert due(spec, cursor, created + timedelta(hours=5)) == ([], cursor)
    assert next_slot(spec, cursor) == datetime(2026, 12, 10, 9, tzinfo=SEOUL)
