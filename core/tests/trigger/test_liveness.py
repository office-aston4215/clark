"""Reports once per source (D-R) and one stalled account or trigger never holds up another (D-AV), on an in-memory
database: no stack needed."""

import asyncio

import pytest

from clark.trigger import calendar, events, gmail

A, B = "a@example.com", "b@example.com"


class MemDb:
    """Rows in memory; `select` and `update` match on equal columns, as PostgREST's eq does."""

    def __init__(self, triggers, agents):
        self.tables = {"triggers": triggers, "agents": agents}
        self.reports: list[str] = []

    async def select(self, table, order=None, **where):
        return [r for r in self.tables.get(table, []) if all(r.get(k) == v for k, v in where.items())]

    async def update(self, table, values, **where):
        found = await self.select(table, **where)
        for row in found:
            row.update(values)
        return found

    async def rpc(self, name, *, p_id, p_old, p_new):
        assert name == "trigger_cursor_store"
        return bool(await self.update("triggers", {"cursor": p_new}, id=p_id, cursor=p_old))

    async def insert(self, table, row):
        self.reports.append(row["body"])
        return row

    async def core(self):
        return {"id": "core"}

    async def superior(self, agent_id):
        return "core"

    async def setting(self, key):
        return {
            "google.pubsub": {"project": "p", "topic": "t", "subscription": "s", "account": None},
            "hooks.public_url": "https://example.com/hooks",
        }[key]


def row(n, kind, account, **spec):
    return {
        "id": f"t{n}",
        "agent_id": "ag",
        "kind": kind,
        "enabled": True,
        "problem": None,
        "cursor": {},
        "spec": {"account": account, **spec},
    }


AGENT = {"id": "ag", "slug": "ag", "permissions": {"google_accounts": [A, B]}}


async def test_a_changing_reason_is_reported_once():
    db = MemDb([row(1, "gmail", A, label="INBOX")], [AGENT])
    (trigger,) = db.tables["triggers"]
    for reason in ("ConnectError", "ReadTimeout", "503"):
        text = f"{gmail.WATCH_PROBLEM}{A} failed ({reason}); it is tried again."
        await events.report(db, [trigger], gmail.WATCH_PROBLEM, text, gmail.PULL_STOPPED)
    assert len(db.reports) == 1
    assert trigger["problem"] == f"{gmail.WATCH_PROBLEM}{A} failed (503); it is tried again."


class Hanging:
    async def call(self, *args, **kwargs):
        await asyncio.Event().wait()

    async def pages(self, *args, **kwargs):
        await asyncio.Event().wait()
        yield {}


class Answering:
    async def call(self, method, url, **kwargs):
        if url.endswith("/watch") and "calendars" in url:
            return {"id": kwargs["json"]["id"], "resourceId": "r", "expiration": "4102444800000"}
        return {"historyId": "7"}

    async def pages(self, url, params):
        yield {"items": [], "nextSyncToken": "s1"}


async def until(check, seconds=5):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.01)


async def test_one_account_storm_does_not_block_another():
    started = []

    class Counting(Hanging):
        async def call(self, *args, **kwargs):
            started.append(1)
            await super().call(*args, **kwargs)

    def api_for(acct):
        return Counting() if acct == A else Answering()

    db = MemDb([row(1, "gmail", A, label="INBOX"), row(2, "gmail", B, label="INBOX")], [AGENT])
    _, b = db.tables["triggers"]
    try:
        await asyncio.wait_for(gmail.keep_watches(db, api_for), 5)  # returns although A never answers
        await until(lambda: b["cursor"].get("watch_renewed_at"))
        await asyncio.wait_for(gmail.keep_watches(db, api_for), 5)
        assert started == [1]  # A's task from the first pass still runs: the second pass skips A
        await until(lambda: list(gmail._keeping) == [A])  # B's finished task is reaped
    finally:
        for task in list(gmail._keeping.values()):
            task.cancel()


async def test_one_hung_trigger_does_not_hold_up_another():
    db = MemDb([row(1, "calendar", A, calendar="primary"), row(2, "calendar", B, calendar="primary")], [AGENT])
    _, b = db.tables["triggers"]
    try:
        await asyncio.wait_for(calendar.keep_channels(db, lambda acct: Hanging() if acct == A else Answering()), 5)
        await until(lambda: b["cursor"].get("channel_id"))
    finally:
        for task in list(calendar._keeping.values()):
            task.cancel()


async def test_unpermitted_trigger_opens_no_watch_or_channel():
    calls = []

    class Recording(Answering):
        async def call(self, method, url, **kwargs):
            calls.append(url)
            return await super().call(method, url, **kwargs)

    nobody = {**AGENT, "permissions": {}}
    db = MemDb([row(1, "gmail", A, label="INBOX"), row(2, "calendar", A, calendar="primary")], [nobody])
    await gmail.keep_watches(db, lambda acct: Recording())
    await asyncio.gather(*gmail._keeping.values())
    await calendar.keep_channels(db, lambda acct: Recording())
    await asyncio.gather(*calendar._keeping.values())
    assert calls == []
    assert all(r["problem"].startswith(events.PERMISSION_PROBLEM) for r in db.tables["triggers"])


async def test_pull_is_started_again_in_30_s(monkeypatch):
    waits = []

    async def pull(db):
        raise RuntimeError("stream broke")

    async def sleep(seconds):
        waits.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(gmail, "pull", pull)
    monkeypatch.setattr(gmail.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await gmail.pulling(None)
    assert waits == [gmail.PULL_RETRY_SECONDS] == [30]
