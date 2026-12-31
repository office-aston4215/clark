"""Agent rows for the executor tests on the isolated stack: `agents` makes them, `core` is the seeded Core."""

import uuid

import pytest
from ledger_helpers import core_cleanup, core_snapshot

from clark.agent.ledger import Ledger


@pytest.fixture
async def agents(db):
    made = []

    async def make(**cols):
        slug = f"t-exec-{uuid.uuid4().hex[:8]}"
        # no memory access: a transcript holds only what a test puts in it, never the memory bundle
        row = await db.insert(
            "agents", {"slug": slug, "name": slug, "enabled": False, "permissions": {"memory": "none"}, **cols}
        )
        made.append(row["id"])
        return row

    yield make
    for agent_id in made:
        await db.delete("agents", id=agent_id)  # cascades to messages, tasks, sessions, items, calls


@pytest.fixture
async def core(db):
    """The seeded Core row (the one human_channel agent); the test's Core rows are deleted afterwards."""
    (row,) = await db.select("agents", slug="core")
    left = await Ledger(db, row["id"]).open([])
    assert not left, f"Core has open tasks on the test stack: {left}"  # an earlier test's: a run would take them up
    before = await core_snapshot(db, row)
    yield row
    await core_cleanup(db, row, before)
