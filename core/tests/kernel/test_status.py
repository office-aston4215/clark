"""The attention line Core's run starts with (D-EO): only when something needs attention."""

from datetime import UTC, datetime

from clark.kernel.status import Status, up

NOW = datetime(2026, 12, 19, tzinfo=UTC)


def status(**changed) -> Status:
    fields = {
        "now": NOW,
        "emergency_stop": False,
        "last_backup": None,
        "processes": [],
        "agents": {},
        "tasks": [],
        "approvals": [],
        "failing": [],
        "core_errors": [],
        "devices": [],
        "stall_seconds": 120,
    }
    return Status(**{**fields, **changed})


def test_a_process_is_up_for_a_minute_after_its_beat():
    assert up("2026-12-18T23:59:01+00:00", NOW)
    assert not up("2026-12-18T23:59:00+00:00", NOW)
    assert not up(None, NOW)


def test_no_line_when_nothing_needs_attention():
    fresh = {"state": "running", "heartbeat_at": "2026-12-18T23:59:30+00:00"}
    assert status(tasks=[fresh, {"state": "waiting", "heartbeat_at": "2026-12-18T00:00:00+00:00"}]).attention() is None


def test_line_counts_what_needs_attention():
    stalled = {"state": "running", "heartbeat_at": "2026-12-18T23:50:00+00:00"}
    fresh = {"state": "running", "heartbeat_at": "2026-12-18T23:59:30+00:00"}
    line = status(approvals=[{}, {}], tasks=[stalled, fresh]).attention()
    assert line == "System: 2 approvals waiting, 1 task stalled, emergency stop off."
    assert status(failing=[{}]).attention() == "System: 1 event failing, emergency stop off."
    assert status(core_errors=[{}]).attention() == "System: 1 error report not read, emergency stop off."
    assert status(core_errors=[{}, {}]).attention() == "System: 2 error reports not read, emergency stop off."
    assert status(emergency_stop=True).attention() == "System: emergency stop on."


def test_a_narrowed_status_holds_only_those_agents():
    task = {"id": "t", "agent_id": "a"}
    s = status(
        agents={"a": "one", "b": "two"},
        processes=[("agent:one", None), ("agent:two", None), ("supervisor", None)],
        tasks=[task, {"id": "u", "agent_id": "b"}],
        approvals=[{"agent_id": "b"}],
        failing=[{"agent_id": "b"}],
        core_errors=[{"to_agent": "b", "body": "x"}],
    ).only({"a"})
    assert (s.processes, s.tasks, s.approvals, s.failing, s.core_errors) == ([("agent:one", None)], [task], [], [], [])


def test_a_slow_disk_needs_attention_for_an_hour():
    assert (
        status(disk_slow="2026-12-18T23:30:00+00:00").attention()
        == "System: the database's disk is slow, emergency stop off."
    )
    assert status(disk_slow="2026-12-18T22:59:00+00:00").attention() is None
