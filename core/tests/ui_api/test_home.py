"""Home's view: the usage stack and the device lines, from rows (no database)."""

from collections import deque
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from clark.ui_api import home, views


def _row(day: date, agent: str, provider: str, i: int, o: int, model: str | None = None) -> dict:
    at = datetime(day.year, day.month, day.day, 12).astimezone().isoformat()
    return {
        "at": at,
        "agent_id": agent,
        "provider": provider,
        "model": model,
        "input": i,
        "output": o,
        "cache_read": None,
        "cache_write": 1,
    }


def test_usage_stacks_core_the_busiest_agent_and_the_rest():
    today = date(2026, 12, 20)
    slugs = {"c": "core", "r": "research", "m": "mail"}
    rows = [
        _row(today, "c", "anthropic", 10, 5),
        _row(today, "r", "openai", 100, 0),
        _row(today, "m", None, 1, 1),
        _row(today - timedelta(days=40), "c", "anthropic", 999, 0),
    ]
    u = home.usage_days(rows, slugs, "core", today, datetime.now().astimezone().tzinfo)
    assert u["series"] == ["core", "research", "others"]
    assert len(u["days"]) == home.DAYS
    assert u["days"][-1] == {"date": "2026-12-20", "parts": [16, 101, 3], "usd": [0.0, 0.0, 0.0]}  # no prices read
    assert u["prompt"] == 11 + 101 + 2 and u["output"] == 6  # cache writes count as prompt; the old row is out
    assert [p["name"] for p in u["providers"]] == ["openai", "anthropic", "local"]


def test_usage_is_priced_in_dollars_beside_its_tokens():
    """The card's Dollars view: each row priced by the model it ran on, as a key's own counting prices it (D-FY)."""
    today = date(2026, 12, 20)
    rows = [
        {**_row(today, "c", "anthropic", 1_000_000, 500_000, "claude"), "cache_write": 0},
        {**_row(today, "r", "openai", 1_000_000, 0, "gpt"), "cache_write": 0},
    ]
    prices = {"anthropic": {"claude": {"input": 3, "output": 15}}, "openai": {"gpt": {"input": 1, "output": 4}}}
    u = home.usage_days(rows, {"c": "core", "r": "research"}, "core", today, UTC, prices=prices)
    assert u["priced"] is True and u["unpriced"] == []
    assert u["prompt"] == 2_000_000 and u["output"] == 500_000  # the tokens are unchanged
    assert u["prompt_usd"] == 4.0 and u["output_usd"] == 7.5
    assert u["days"][-1]["parts"] == [1_500_000, 1_000_000, 0] and u["days"][-1]["usd"] == [10.5, 1.0, 0.0]
    assert [(p["name"], p["usd"]) for p in u["providers"]] == [("anthropic", 10.5), ("openai", 1.0)]


def test_a_model_with_no_price_is_named_and_a_local_one_is_free():
    today = date(2026, 12, 20)
    rows = [
        {**_row(today, "c", "anthropic", 7, 7, "new-one"), "cache_write": 0},
        {**_row(today, "c", "local", 1_000_000, 0, "qwen"), "cache_write": 0},
    ]
    prices = {"anthropic": {"claude": {"input": 3, "output": 15}}, "openai": {}, "google": {}}
    u = home.usage_days(rows, {"c": "core"}, "core", today, UTC, prices=prices)
    assert u["unpriced"] == ["new-one"]  # no bill comes for a local model: it is free, not unpriced
    assert u["prompt_usd"] == 0.0 and u["output_usd"] == 0.0  # named, never counted as free (D-FY)
    assert [(p["name"], p["usd"]) for p in u["providers"]] == [("local", 0.0), ("anthropic", 0.0)]


def test_without_prices_the_card_is_told_so_rather_than_shown_zero():
    today = date(2026, 12, 20)
    u = home.usage_days([_row(today, "c", "anthropic", 10, 5, "claude")], {"c": "core"}, "core", today, UTC, prices={})
    assert u["priced"] is False and u["prompt_usd"] == 0.0 and u["unpriced"] == []


def test_a_day_is_the_owners_not_the_computers():
    row = {**_row(date(2026, 12, 20), "c", "anthropic", 1, 0), "at": "2026-12-19T16:00:00+00:00"}  # 01:00 in Seoul
    u = home.usage_days([row], {"c": "core"}, "core", date(2026, 12, 20), ZoneInfo("Asia/Seoul"))
    assert u["days"][-1]["parts"][0] == 2  # one cache write is in `_row`


def test_device_lines():
    now = datetime(2026, 12, 20, 5, tzinfo=UTC)
    on = {"connected_at": "2026-12-20T04:00:00+00:00", "disconnected_at": None}
    pc = home.device_line({**on, "platform": "windows", "screen_on": True, "locked": False}, True, now)
    assert pc == {"line": "Core · in use", "dot": "ok"}
    phone = home.device_line({**on, "platform": "android", "locked": True, "battery": 82}, False, now)
    assert phone == {"line": "Locked · 82%", "dot": "warn"}
    off = {
        "platform": "windows",
        "connected_at": "2026-12-20T01:00:00+00:00",
        "disconnected_at": "2026-12-20T03:00:00+00:00",
    }
    assert home.device_line(off, False, now) == {"line": "Offline · 2h ago", "dot": "off"}
    watch = home.device_line({**on, "platform": "wear", "locked": False, "battery": 41}, False, now)
    assert watch["line"].endswith("41%")


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(home, "perf_counter", lambda: now[0])
    monkeypatch.setattr(home, "_delays", deque(maxlen=home.DELAYS))
    return now


async def test_the_delay_keeps_the_last_minute_and_a_gap_for_no_answer(clock):
    class SlowDb:
        takes: float | None = 0.012
        calls = 0

        async def select(self, table, **eq):
            self.calls += 1
            if self.takes is None:
                raise httpx.ConnectError("down")
            clock[0] += self.takes

    db = SlowDb()
    assert await home._delay(db, {}) == {"ms": [12]}  # pyright: ignore[reportArgumentType]
    assert await home._delay(db, {}) == {"ms": [12]} and db.calls == 1  # pyright: ignore[reportArgumentType]
    clock[0] += home.DELAY_SECONDS
    db.takes = None
    assert await home._delay(db, {}) == {"ms": [12, None]}  # pyright: ignore[reportArgumentType]
    clock[0] += 3600  # Home was closed for an hour
    db.takes = 0.0001
    assert await home._delay(db, {}) == {"ms": [1]}  # pyright: ignore[reportArgumentType]


async def test_a_heartbeat_shows_within_a_second():
    class Db:
        async def select(self, table, **kw):
            assert (table, kw) == ("heartbeats", {"order": "id", "kind": "process"})
            return [
                {"kind": "process", "id": "voice", "at": "2026-12-20T05:00:00+00:00"},
                {"kind": "process", "id": "llm", "at": "2026-12-20T04:00:00+00:00"},
            ]

        async def rpc(self, name):
            assert name == "db_now"
            return "2026-12-20T05:00:07+00:00"

    view = views.VIEWS["beats"]
    assert view.every == 1  # HEARTBEAT_SECONDS here showed ages of up to 20 s that never went back to 0
    assert await view.read(Db(), {}) == {
        "now": "2026-12-20T05:00:07+00:00",
        "processes": [  # pyright: ignore[reportArgumentType]
            {"name": "voice", "at": "2026-12-20T05:00:00+00:00", "up": True},
            {"name": "llm", "at": "2026-12-20T04:00:00+00:00", "up": False},
        ],
    }


async def test_the_schedule_says_what_it_could_not_read(monkeypatch):
    class Api:
        def __init__(self, account):
            self.account = account
            self.checked = (datetime.now(UTC), "invalid_grant") if account == "out@x.com" else None

        async def pages(self, url, params):
            if self.account == "broken@x.com":
                raise httpx.ConnectError("down")
            if self.account == "out@x.com":
                raise home.google.GoogleError("invalid_grant")
            yield {
                "items": [
                    {"id": "e", "summary": "Trip", "start": {"date": "2026-12-19"}, "end": {"date": "2026-12-22"}}
                ]
            }

    async def accounts(db):
        return ["ok@x.com", "mail@x.com", "broken@x.com", "old@x.com", "out@x.com"]

    monkeypatch.setattr(home, "_calendar", None)
    monkeypatch.setattr(home.google, "accounts", accounts)
    monkeypatch.setattr(
        home.google,
        "granted_scopes",
        lambda a: {"mail@x.com": ["openid"], "old@x.com": []}.get(a, [home.CALENDAR_SCOPE]),
    )
    monkeypatch.setattr(home.google, "api_for", Api)
    got = await home.schedule(None, datetime(2026, 12, 20, 9, tzinfo=UTC))  # pyright: ignore[reportArgumentType]
    assert [(e["account"], e["summary"]) for e in got["events"]] == [("ok@x.com", "Trip"), ("old@x.com", "Trip")]
    assert (got["accounts"], got["no_permission"], got["problems"]) == (5, ["mail@x.com"], ["broken@x.com"])
    assert got["signed_out"] == ["out@x.com"]  # as Connections says it: "Sign in again"


def test_usage_of_no_agent_is_never_a_series():
    """Memory extraction runs for no Agent: its tokens count under `others`, however many they are."""
    day = date(2026, 12, 20)
    u = home.usage_days(
        [_row(day, None, "anthropic", 900, 0), _row(day, "r", "anthropic", 1, 0)],
        {"c": "core", "r": "research"},
        "core",
        day,
        datetime.now().astimezone().tzinfo,
    )
    assert u["series"] == ["core", "research", "others"] and u["days"][-1]["parts"][2] >= 900


async def test_the_setup_list_reads_what_is_done_and_goes_when_all_is(monkeypatch):
    class Db:
        hidden, said = False, 0
        keys, model = [], None

        async def setting(self, key):
            assert key == "home.setup_hidden"
            return self.hidden

        async def select(self, table, **kw):
            return self.keys if table == "api_keys" else [{"model": self.model}]

    async def accounts(db):
        return ["a@x.com"]

    async def count(db, table, **kw):
        return db.said

    monkeypatch.setattr(home.google, "accounts", accounts)
    monkeypatch.setattr(home.ops, "count", count)
    db = Db()

    async def done(devices):
        steps = await home.setup_steps(db, devices)  # pyright: ignore[reportArgumentType]
        return steps and [s["id"] for s in steps if s["done"]]

    assert await done([{"platform": "windows"}]) == ["installed", "google"]
    db.model = {"provider": "local", "model": "Qwen"}  # a local model needs no account
    db.said = 1
    assert await done([]) == ["installed", "model", "google", "message"]
    assert await done([{"platform": "android"}]) is None
    db.said, db.hidden = 0, True
    assert await done([]) is None
