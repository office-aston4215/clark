"""What a key used, against the real tables (marker db)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.kernel import budget

pytestmark = pytest.mark.db


@pytest.fixture
async def make(db):
    """Makes api_keys rows; what hangs on them goes with them."""
    made: list[str] = []

    async def key(provider: str, kind: str) -> dict:
        row = await db.insert(
            "api_keys", {"provider": provider, "kind": kind, "label": f"t-{uuid.uuid4().hex[:8]}", "priority": 99}
        )
        made.append(row["id"])
        return row

    yield key
    for id_ in made:
        await db.delete("api_keys", id=id_)


async def test_use_is_counted_kept_and_told(db, make):
    now = datetime.now(UTC)
    ends, resets = now + timedelta(hours=2), (now + timedelta(hours=1)).isoformat()
    api, sub = await make("openai", "api_key"), await make("anthropic", "token")
    await db.upsert(
        "key_budgets", [{"key_id": api["id"], "span": "five_hour", "amount": 5, "refresh_at": ends.isoformat()}]
    )
    # the period before
    await db.insert("key_usage", {"key_id": api["id"], "amount": 3, "at": (now - timedelta(hours=4)).isoformat()})
    await budget.note(db, api["id"], 1.5, "m")
    await budget.note(db, api["id"], 0.25)
    await budget.note(db, api["id"], None, "new")
    for percent in (61, 62):  # the second reading takes the place of the first
        await budget.read(
            db,
            sub["id"],
            {"five_hour": {"percent": percent, "resets_at": resets}, "week": {"percent": 7, "resets_at": None}},
        )

    out = await budget.view(db, [api, sub], datetime.now(UTC))

    five, week, month = out[api["id"]]["spans"]
    assert (five["percent"], five["used"], five["amount"]) == (35, 1.75, 5)
    assert datetime.fromisoformat(five["refresh_at"]) == ends
    assert week["percent"] is None and month["percent"] is None
    assert (out[api["id"]]["unit"], out[api["id"]]["unpriced"], out[api["id"]]["read_at"]) == ("usd", ["new"], None)
    five, week, month = out[sub["id"]]["spans"]
    assert [s["percent"] for s in (five, week, month)] == [62, 7, None]
    assert datetime.fromisoformat(five["refresh_at"]) == datetime.fromisoformat(resets)
    assert datetime.fromisoformat(out[sub["id"]]["read_at"]) >= now
