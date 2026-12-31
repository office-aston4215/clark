"""A key's spans, prices and what the page is told (D-FY)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from clark.kernel import budget
from clark.providers.base import Usage

SEOUL = ZoneInfo("Asia/Seoul")


def at(text: str) -> datetime:
    return datetime.fromisoformat(text + "+09:00")


@pytest.mark.parametrize(
    ("span", "anchor", "now", "start", "end"),
    [
        ("five_hour", "2026-12-23T18:00", "2026-12-23T14:00", "2026-12-23T13:00", "2026-12-23T18:00"),
        (
            "five_hour",
            "2026-12-23T18:00",
            "2026-12-24T04:00",
            "2026-12-24T04:00",
            "2026-12-24T09:00",
        ),  # the refresh itself starts the next
        ("week", "2026-12-28T09:00", "2027-01-05T10:00", "2027-01-04T09:00", "2027-01-11T09:00"),
        ("month", "2027-01-31T00:00", "2027-02-15T00:00", "2027-01-31T00:00", "2027-02-28T00:00"),
        ("month", "2027-01-31T00:00", "2027-03-01T00:00", "2027-02-28T00:00", "2027-03-31T00:00"),  # back on the 31st
        ("month", "2027-01-01T00:00", "2026-12-23T00:00", "2026-12-01T00:00", "2027-01-01T00:00"),
    ],
)
def test_the_period_now_is_in(span, anchor, now, start, end):
    assert budget.period(span, at(anchor), at(now), SEOUL) == (at(start), at(end))


def test_a_long_prompt_costs_its_tier():
    price = {
        "input": 1,
        "output": 10,
        "cache_read": 0.1,
        "tiers": [{"input": 2, "output": 20, "cache_read": 0.2, "tier": {"type": "context", "size": 100}}],
    }
    assert budget.cost(price, Usage(50, 1, 50, 0)) == pytest.approx(65e-6)
    assert budget.cost(price, Usage(51, 1, 50, 0)) == pytest.approx(132e-6)
    assert budget.cost(price, Usage(500, 0, 0, 0, context=90)) == pytest.approx(500e-6)  # a turn's sum of short calls
    assert budget.cost(price, Usage(0, 0, 0, 10)) == pytest.approx(10e-6)  # no price of its own: as input


class Db:
    def __init__(self, **tables):
        self.tables = {"key_budgets": [], "key_windows": [], "model_prices": [], "key_usage": [], **tables}
        self.spent: list[dict] = []
        self.asked: list[dict] = []

    async def setting(self, key):
        return "Asia/Seoul"

    async def select(self, table, **eq):
        return [r for r in self.tables[table] if all(r[k] == v for k, v in eq.items())]

    async def insert(self, table, row):
        self.tables[table].append(row)

    async def rpc(self, name, p):
        self.asked = p
        return self.spent


@pytest.fixture(autouse=True)
def no_prices():
    budget._prices.clear()


async def test_a_call_is_priced_and_a_model_without_a_price_is_kept_as_such():
    db = Db(model_prices=[{"provider": "openai", "models": {"m": {"input": 2, "output": 0}}}])
    await budget.spent(db, "k", "openai", "m", Usage(1_000_000, 0, 0, 0))
    await budget.spent(db, "k", "openai", "new", Usage(5, 0, 0, 0))
    assert db.tables["key_usage"] == [
        {"key_id": "k", "amount": 2.0, "model": "m"},
        {"key_id": "k", "amount": None, "model": "new"},
    ]


async def test_a_failing_write_is_only_logged():
    await budget.note(None, "k", 1.0)
    assert await budget.read(None, "k", {"week": {"percent": 1, "resets_at": None}}) is False


async def test_what_the_page_is_told():
    now = at("2026-12-23T14:00")
    api = {"id": "a", "provider": "openai", "kind": "api_key"}
    sub = {"id": "s", "provider": "anthropic", "kind": "token"}
    read = "2026-12-23T04:58:00+00:00"
    db = Db(
        key_budgets=[{"key_id": "a", "span": "five_hour", "amount": 5, "refresh_at": "2026-12-23T18:00:00+09:00"}],
        key_windows=[
            {
                "key_id": "s",
                "span": "five_hour",
                "percent": 62,
                "resets_at": "2026-12-23T17:00:00+09:00",
                "read_at": read,
            },
            {"key_id": "s", "span": "week", "percent": 41, "resets_at": "2026-12-23T13:00:00+09:00", "read_at": read},
        ],
    )
    db.spent = [{"key_id": "a", "span": "five_hour", "used": 4.1, "unpriced": ["new"]}]
    out = await budget.view(db, [api, sub], now)
    assert [datetime.fromisoformat(a["since"]) for a in db.asked] == [at("2026-12-23T13:00")]
    assert out["a"]["unit"] == "usd" and out["a"]["unpriced"] == ["new"]
    (five, week, _) = out["a"]["spans"]
    assert (five["percent"], five["used"], five["amount"]) == (82, 4.1, 5)
    assert datetime.fromisoformat(five["refresh_at"]) == at("2026-12-23T18:00")
    assert week == {"span": "week", "percent": None, "used": None, "amount": None, "refresh_at": None}
    assert out["s"]["read_at"] == read
    assert [s["percent"] for s in out["s"]["spans"]] == [62, None, None]  # the week refreshed since it was read
    assert out["s"]["spans"][1]["refresh_at"] == "2026-12-23T13:00:00+09:00"
