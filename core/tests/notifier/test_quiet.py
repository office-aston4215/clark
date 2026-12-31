"""Quiet hours on the report ladder, without a database."""

from datetime import UTC, datetime

from clark.notifier import ladder


async def test_quiet_hours_hold_a_due_report_until_they_end(monkeypatch):
    """No database: a due report at a closed gate neither rings nor speaks, and the pass wakes at the end."""
    now, end = datetime(2026, 12, 9, 15, tzinfo=UTC), datetime(2026, 12, 9, 22, tzinfo=UTC)

    async def nothing(*args):
        return None

    async def due(*args):
        return [{"id": "r1", "ladder_tries": 0}], None

    async def closed_gate(db, at):
        return False, "quiet hours"

    async def until(db, at):
        return end

    class Db:
        async def setting(self, key):
            return 300

        async def select(self, table, **kw):
            return [{"emergency_stop": False}]  # and no rpc: a call would raise

    monkeypatch.setattr(ladder, "results", nothing)
    monkeypatch.setattr(ladder, "approvals", nothing)
    monkeypatch.setattr(ladder, "deadline", due)
    monkeypatch.setattr(ladder.voice_gate, "eligible", closed_gate)
    monkeypatch.setattr(ladder.voice_gate, "quiet_until", until)
    assert await ladder.step(Db(), now, set()) == end
