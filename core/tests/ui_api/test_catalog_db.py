"""The stored model lists against the real tables (marker db)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.ui_api import catalog

pytestmark = pytest.mark.db


@pytest.fixture
async def agent(db):
    row = await db.insert(
        "agents",
        {
            "slug": f"t-cat-{uuid.uuid4().hex[:8]}",
            "name": "t",
            "enabled": False,
            "model": {"provider": "openai", "model": "old"},
        },
    )
    yield row
    await db.delete("agents", id=row["id"])


async def test_picking_a_model_clears_the_mark(db, agent):
    async def gone():
        return (await db.select("agents", id=agent["id"]))[0]["model_gone"]

    await db.update("agents", {"model_gone": "2026-12-22T00:00:00+00:00"}, id=agent["id"])
    await db.update("agents", {"name": "u"}, id=agent["id"])
    assert await gone()  # another edit keeps it
    await db.update("agents", {"model": {"provider": "openai", "model": "new"}}, id=agent["id"])
    assert await gone() is None


async def test_a_list_is_stored_per_provider(db):
    before = await db.select("model_lists", provider="google")
    try:
        for n in (1, 2):
            await db.upsert("model_lists", {"provider": "google", "models": [{"id": str(n)}], "whole": True})
        assert [r["models"] for r in await db.select("model_lists", provider="google")] == [[{"id": "2"}]]
    finally:
        await db.delete("model_lists", provider="google")
        for row in before:
            await db.insert("model_lists", row)


async def test_a_model_that_left_the_list_marks_its_agent(db, agent):
    never = await db.insert(
        "agents",
        {
            "slug": f"t-cat-{uuid.uuid4().hex[:8]}",
            "name": "t",
            "enabled": False,
            "model": {"provider": "openai", "model": "never"},
        },
    )

    async def marks():
        return [(await db.select("agents", id=a["id"]))[0]["model_gone"] for a in (agent, never)]

    at = "2026-12-22T00:00:00+00:00"
    try:
        await catalog._mark_gone(db, "openai", {"old", "kept"}, {"kept"}, at)
        marked, other = await marks()
        assert datetime.fromisoformat(marked) == datetime.fromisoformat(at) and other is None
        await catalog._mark_gone(db, "openai", {"kept"}, {"kept", "old"}, at)
        assert await marks() == [None, None]
    finally:
        await db.delete("agents", id=never["id"])


async def test_the_view_offers_only_what_a_key_can_use_now(db, monkeypatch):
    monkeypatch.setattr(catalog, "has_value", lambda key: True)
    monkeypatch.setattr(catalog.models, "local_models", list)
    monkeypatch.setattr(catalog.models, "loaded", lambda: None)
    label = f"t-{uuid.uuid4().hex[:6]}"

    async def google():
        return next(p for p in (await catalog.view(db, {}))["providers"] if p["provider"] == "google")

    if await db.select("api_keys", provider="google") or await db.select("model_lists", provider="google"):
        pytest.skip("the test stack has a google key of its own")
    assert (await google())["state"] == "no_key"
    key = await db.insert("api_keys", {"provider": "google", "label": label, "priority": 99})
    try:
        assert (await google())["state"] == "reading"
        now = datetime.now(UTC)
        await db.upsert(
            "model_lists",
            {
                "provider": "google",
                "whole": True,
                "read_at": now.isoformat(),
                "models": [{"id": "gemini-3-pro", "name": "Gemini 3 Pro", "context": 1, "seen": None}],
            },
        )
        until = (now + timedelta(hours=1)).isoformat()
        await db.insert(
            "model_limits",
            {"provider": "google", "model": "gemini-3-pro", "credential": key["id"], "until": until, "reason": "limit"},
        )
        card = await google()
        assert (card["state"], card["key"]) == ("ok", f"Key “{label}”") and card["models"][0]["until"]
        await db.update("api_keys", {"broken": "unauthorized"}, id=key["id"])
        assert (await google())["state"] == "refused"
    finally:
        await db.delete("model_limits", credential=key["id"])
        await db.delete("model_lists", provider="google")
        await db.delete("api_keys", id=key["id"])


async def test_a_model_picked_during_the_marking_is_not_marked(db, agent, monkeypatch):
    real = db.select

    async def then_picked(table, **kw):
        rows = await real(table, **kw)
        await db.update("agents", {"model": {"provider": "openai", "model": "picked"}}, id=agent["id"])
        return rows

    monkeypatch.setattr(db, "select", then_picked)
    await catalog._mark_gone(db, "openai", {"old"}, set(), "2026-12-22T00:00:00+00:00")
    assert (await real("agents", id=agent["id"]))[0]["model_gone"] is None
