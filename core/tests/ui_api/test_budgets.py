"""Budgets of API keys, and a subscription's use read on request and in the background."""

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial
from zoneinfo import ZoneInfo

import httpx
import pytest

from clark.kernel import budget
from clark.kernel.db import PRIMARY_KEYS
from clark.kernel.keys import Key
from clark.protocol import ui
from clark.ui_api import budgets, ops

API = {
    "id": "a",
    "provider": "openai",
    "kind": "api_key",
    "label": "Work",
    "region": None,
    "broken": None,
    "priority": 1,
}
SUB = {
    "id": "s",
    "provider": "anthropic",
    "kind": "token",
    "label": "Me",
    "region": None,
    "broken": None,
    "priority": 1,
}


class Db:
    def __init__(self):
        self.tables = {"api_keys": [API, SUB], "key_budgets": [], "key_windows": [], "model_prices": []}
        self.audits = []

    async def setting(self, key):
        return "Asia/Seoul"

    async def select(self, table, **eq):
        eq = {k: v for k, v in eq.items() if k not in ("order", "is_null")}
        return [r for r in self.tables[table] if all(r[k] == v for k, v in eq.items())]

    async def upsert(self, table, row):
        for r in row if isinstance(row, list) else [row]:
            await self.delete(table, **{k: r[k] for k in PRIMARY_KEYS[table]})
            self.tables[table].append(r)

    async def delete(self, table, **eq):
        self.tables[table] = [r for r in self.tables[table] if not all(r[k] == v for k, v in eq.items())]

    async def rpc(self, name, **args):
        self.audits.append(args)


async def call(db, op, **args):
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), ops.Caller(str(uuid.uuid4()), "android"))


def soon(**by):
    return (datetime.now(UTC) + timedelta(**by)).isoformat()


async def test_a_budget_is_set_changed_and_cleared():
    db, week = Db(), {"amount": 40, "refresh_at": soon(days=5)}
    assert (
        await call(
            db,
            "key.budget",
            provider="openai",
            label="Work",
            five_hour={"amount": 5, "refresh_at": soon(hours=4)},
            week=week,
        )
    ).ok
    assert {(b["span"], b["amount"]) for b in db.tables["key_budgets"]} == {("five_hour", 5), ("week", 40)}
    assert (await call(db, "key.budget", provider="openai", label="Work", week=week)).ok
    assert [b["span"] for b in db.tables["key_budgets"]] == ["week"]
    assert db.audits[-1]["p_action"] == "key.budget"


async def test_a_failed_write_loses_no_budget(monkeypatch):
    db = Db()
    old = [{"key_id": "a", "span": s, "amount": 9, "refresh_at": soon(hours=4)} for s in ("five_hour", "week")]
    db.tables["key_budgets"] = list(old)

    async def fails(table, row):
        raise ConnectionError("x")

    monkeypatch.setattr(db, "upsert", fails)
    week = {"amount": 40, "refresh_at": soon(days=5)}
    assert (await call(db, "key.budget", provider="openai", label="Work", week=week)).code == "failed"
    assert db.tables["key_budgets"] == old and not db.audits


@pytest.mark.parametrize(
    "args",
    [
        {"five_hour": {"amount": 5, "refresh_at": soon(hours=6)}},  # more than one span away
        {"week": {"amount": 5, "refresh_at": soon(minutes=-1)}},
        {"week": {"amount": 0, "refresh_at": soon(days=1)}},
        {"week": {"amount": 5, "refresh_at": "2027-01-01T00:00:00"}},  # no zone
    ],
)
async def test_a_budget_that_makes_no_sense_is_refused(args):
    db = Db()
    assert (await call(db, "key.budget", provider="openai", label="Work", **args)).code == "invalid" and not db.tables[
        "key_budgets"
    ]


async def test_a_subscription_takes_no_budget_and_an_api_key_no_check():
    db = Db()
    assert (await call(db, "key.budget", provider="anthropic", label="Me")).code == "refused"
    assert (await call(db, "key.usage", provider="openai", label="Work")).code == "refused"


async def test_saving_a_month_again_keeps_its_day():
    """The form shows the next refresh, Feb 28 for a budget of the 31st: saved as shown, it must not become the 28th."""
    db = Db()
    old = {"key_id": "a", "span": "month", "amount": 9, "refresh_at": "2020-01-31T00:00:00+09:00"}
    db.tables["key_budgets"] = [old]
    end = budget.period("month", datetime.fromisoformat(old["refresh_at"]), datetime.now(UTC), ZoneInfo("Asia/Seoul"))[
        1
    ]
    assert (
        await call(
            db, "key.budget", provider="openai", label="Work", month={"amount": 10, "refresh_at": end.isoformat()}
        )
    ).ok
    assert (db.tables["key_budgets"][0]["amount"], db.tables["key_budgets"][0]["refresh_at"]) == (10, old["refresh_at"])


async def test_check_now_stores_the_reading_and_names_no_secret_when_it_fails(monkeypatch):
    db, said = Db(), {"five_hour": {"percent": 62, "resets_at": None}}
    monkeypatch.setattr(budgets, "secret", lambda name: "tok-secret")
    monkeypatch.setattr(budgets, "has_value", lambda key: True)

    async def works(key, value):
        return said

    async def fails(key, value):
        raise ConnectionError("tok-secret")

    monkeypatch.setitem(budgets.READERS, "anthropic", works)
    assert (await call(db, "key.usage", provider="anthropic", label="Me")).ok
    assert db.tables["key_windows"][0]["percent"] == 62

    async def down(table, row):
        raise OSError("down")

    with monkeypatch.context() as mp:
        mp.setattr(db, "upsert", down)
        out = await call(db, "key.usage", provider="anthropic", label="Me")
    assert (out.code, out.message) == ("failed", "The usage was read but could not be saved. Try again.")
    monkeypatch.setitem(budgets.READERS, "anthropic", fails)
    out = await call(db, "key.usage", provider="anthropic", label="Me")
    assert out.code == "failed" and "tok-secret" not in out.message


@pytest.mark.parametrize(
    ("provider", "says"), [("anthropic", "has no value"), ("openai", "not signed in on the Main PC")]
)
async def test_check_now_starts_nothing_for_a_key_without_its_value(monkeypatch, provider, says):
    db, asked = Db(), []
    db.tables["api_keys"] = [{**SUB, "provider": provider}]
    monkeypatch.setattr(budgets, "has_value", lambda key: False)

    async def reader(key, value):
        asked.append(key.id)
        return {}

    monkeypatch.setitem(budgets.READERS, provider, reader)
    out = await call(db, "key.usage", provider=provider, label="Me")
    assert out.code == "refused" and says in out.message and not asked


async def test_the_background_reads_prices_once_a_day_and_never_asks_claude(monkeypatch):
    db, asked = Db(), []
    db.tables["api_keys"] = [SUB, {**SUB, "id": "c", "provider": "openai"}]
    monkeypatch.setattr(budgets, "has_value", lambda key: True)
    monkeypatch.setattr(budgets, "secret", lambda name: None)

    async def prices():
        asked.append("prices")
        return {"openai": {"m": {"input": 1, "output": 2}}}

    async def reader(key: Key, value):
        asked.append(key.provider)
        return {"week": {"percent": 1, "resets_at": None}}

    monkeypatch.setattr(budgets, "fetch_prices", prices)
    monkeypatch.setitem(budgets.READERS, "openai", reader)
    monkeypatch.setitem(budgets.READERS, "anthropic", reader)
    await budgets.tick(db)
    db.tables["model_prices"][0]["read_at"] = datetime.now(UTC).isoformat()
    await budgets.tick(db)
    assert asked == ["prices", "openai", "openai"]


async def test_claudes_reader_takes_the_event_of_one_short_turn(monkeypatch):
    from claude_agent_sdk import RateLimitEvent
    from claude_agent_sdk.types import RateLimitInfo

    class Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            info = RateLimitInfo("allowed", raw={"unifiedWindows": {"five_hour": {"utilization": 0.1}}})
            yield RateLimitEvent(rate_limit_info=info, uuid="u", session_id="s")

    @contextlib.asynccontextmanager
    async def session(token, **options):
        yield Client()

    monkeypatch.setattr(budgets.catalog, "claude_session", session)
    assert await budgets._anthropic(Key("s", "anthropic", "token", "Me"), "t") == {
        "five_hour": {"percent": 10, "resets_at": None}
    }


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_the_background_stops_when_cancelled_in_a_read(monkeypatch, cleanup_fails):
    db, reading = Db(), asyncio.Event()
    db.tables["api_keys"] = [{**SUB, "provider": "openai"}]
    db.tables["model_prices"] = [{"provider": "openai", "models": {}, "read_at": datetime.now(UTC).isoformat()}]
    monkeypatch.setattr(budgets, "has_value", lambda key: True)
    monkeypatch.setattr(budgets, "secret", lambda name: None)

    async def hangs(key, value):
        reading.set()
        try:
            await asyncio.Event().wait()
        finally:
            if cleanup_fails:  # its error takes the place of the cancellation
                raise OSError("x")

    monkeypatch.setitem(budgets.READERS, "openai", hangs)
    task = asyncio.create_task(budgets.keep(db))
    await asyncio.wait_for(reading.wait(), 5)
    task.cancel()
    done, _ = await asyncio.wait([task], timeout=5)
    assert done and task.cancelled()


async def test_a_round_that_fails_does_not_end_the_background(monkeypatch):
    rounds = []

    async def tick(db):
        rounds.append(1)
        if len(rounds) == 3:
            raise asyncio.CancelledError
        raise OSError("x")

    monkeypatch.setattr(budgets, "tick", tick)
    monkeypatch.setattr(budgets, "EVERY", 0)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(budgets.keep(Db()), 5)
    assert len(rounds) == 3


async def test_each_part_of_a_round_fails_alone(monkeypatch):
    db, old = Db(), {"provider": "openai", "models": {"m": {"input": 1}}, "read_at": "2026-01-01T00:00:00+00:00"}
    db.tables["model_prices"] = [old]
    db.tables["api_keys"] = [{**SUB, "id": id_, "provider": "openai"} for id_ in ("one", "two")]
    monkeypatch.setattr(budgets, "has_value", lambda key: True)
    monkeypatch.setattr(budgets, "secret", lambda name: None)

    async def fails():
        raise ConnectionError("x")

    async def reader(key, value):
        if key.id == "one":
            raise ConnectionError("x")
        return {"week": {"percent": 5, "resets_at": None}}

    monkeypatch.setattr(budgets, "fetch_prices", fails)
    monkeypatch.setitem(budgets.READERS, "openai", reader)
    await budgets.tick(db)
    assert db.tables["model_prices"] == [old]
    assert [(w["key_id"], w["percent"]) for w in db.tables["key_windows"]] == [("two", 5)]


async def test_a_chatgpt_plan_is_read_from_codex(monkeypatch):
    asked = []

    class Rpc:
        async def request(self, method, params):
            asked.append((method, params))
            return {
                "rateLimits": {
                    "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": None},
                    "secondary": None,
                }
            }

    @contextlib.asynccontextmanager
    async def session(key, value):
        yield Rpc()

    monkeypatch.setattr(budgets.catalog, "codex_rpc", session)
    assert await budgets._openai(Key("k", "openai", "token", "Plus"), "") == {
        "five_hour": {"percent": 12, "resets_at": None}
    }
    assert asked == [("account/rateLimits/read", None)]


async def test_the_prices_are_models_devs_without_the_models_that_have_none(monkeypatch):
    price = {"input": 1, "output": 2}
    listed = {
        p: {"models": {"m": {"id": "m", "cost": price}, "free": {"id": "free"}}} for p in (*budgets.PRICED, "other")
    }
    status = [200, 500]

    def answer(request):
        assert str(request.url) == budgets.PRICES
        return httpx.Response(status.pop(0), json=listed)

    monkeypatch.setattr(budgets.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(answer)))
    assert await budgets.fetch_prices() == {p: {"m": price} for p in budgets.PRICED}
    with pytest.raises(httpx.HTTPStatusError):
        await budgets.fetch_prices()


async def test_a_read_waits_for_the_keys_other_read_and_the_wait_is_not_its_time(monkeypatch):
    key, asked = Key(str(uuid.uuid4()), "openai", "token", "Plus"), []
    monkeypatch.setattr(budgets, "secret", lambda name: None)
    monkeypatch.setattr(budgets, "READ_SECONDS", 0.05)

    async def reader(key, value):
        asked.append(key.id)
        return {"week": {"percent": 5, "resets_at": None}}

    monkeypatch.setitem(budgets.READERS, "openai", reader)
    held = asyncio.Event()

    async def hold():
        async with budgets.catalog.alone(key.id, 60):
            held.set()
            await asyncio.Event().wait()

    holder = asyncio.create_task(hold())
    await asyncio.wait_for(held.wait(), 5)
    waiting = asyncio.create_task(budgets._read(key))
    await asyncio.sleep(0.2)  # longer than the read's own time
    assert not asked and not waiting.done()
    holder.cancel()  # a cancelled holder lets the next one in
    assert await asyncio.wait_for(waiting, 5) == {"week": {"percent": 5, "resets_at": None}}

    async def hangs(key, value):
        await asyncio.Event().wait()

    monkeypatch.setitem(budgets.READERS, "openai", hangs)
    assert await asyncio.wait_for(budgets._read(key), 5) == {}  # one that ran out of time, too
    monkeypatch.setitem(budgets.READERS, "openai", reader)
    assert await asyncio.wait_for(budgets._read(key), 5)
