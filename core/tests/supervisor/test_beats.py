"""The heartbeats the supervisor writes for the processes that write none (`beats`). No database: a fake."""

import asyncio

import httpx
import pytest

from clark.device import link
from clark.supervisor import beats, runner
from clark.supervisor.processes import KEEP_ALIVE

ALL = ("tunnel", "llm", "device", KEEP_ALIVE)


class FakeDb:
    def __init__(self, disconnected_at=None, stored=()):
        self.device = {"id": "pc", "connected_at": "2026-12-22T10:00:00+00:00", "disconnected_at": disconnected_at}
        self.stored, self.written, self.deleted = stored, [], []

    async def select(self, table, *, in_: dict | None = None, **eq):
        if table == "devices":
            return [self.device] if eq["id"] == "pc" else []
        return [{"id": name} for name in self.stored if in_ and name in in_["id"]]

    async def upsert(self, table, rows):
        assert table == "heartbeats" and all(r["kind"] == "process" and r["at"] == "now" for r in rows)
        self.written += [r["id"] for r in rows]

    async def delete(self, table, **eq):
        self.deleted.append(eq["id"])


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr(link, "load_config", lambda: {"device_id": "pc"})


async def written(db, answer=lambda request: httpx.Response(200), running=ALL, desired=ALL):
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        await beats.beat(db, beats.probes(db, http), running, desired)
    return set(db.written)


async def test_each_working_process_beats():
    asked = []

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200)

    assert await written(FakeDb(), answer) == set(ALL)
    assert sorted(asked) == ["http://127.0.0.1:56325/health", "http://127.0.0.1:56327/ready"]


async def test_running_but_not_working_does_not_beat():
    def answer(request):
        if request.url.port == 56327:  # cloudflared runs, not connected to the edge
            return httpx.Response(503)
        raise httpx.ReadTimeout("hung", request=request)

    db = FakeDb(disconnected_at="2026-12-22T11:00:00+00:00")
    assert await written(db, answer) == {KEEP_ALIVE}


async def test_unreadable_device_config_costs_only_its_own_beat(monkeypatch):
    def refused():
        raise ValueError("bad url")

    monkeypatch.setattr(link, "load_config", refused)
    assert await written(FakeDb()) == {"tunnel", "llm", KEEP_ALIVE}


async def test_a_process_that_does_not_run_does_not_beat():
    assert await written(FakeDb(), running=("llm",)) == {"llm"}


async def test_the_beat_of_a_process_no_longer_desired_goes():
    db = FakeDb(stored=("tunnel", "llm"))
    assert await written(db, desired=("llm", "device", KEEP_ALIVE)) == {"llm", "device", KEEP_ALIVE}
    assert db.deleted == ["tunnel"]


async def test_the_supervisor_beats_again_after_a_failed_write(monkeypatch):
    class DownOnce(FakeDb):
        tries = 0

        async def upsert(self, table, rows):
            self.tries += 1
            if self.tries == 1:
                raise httpx.ConnectError("the database is down")
            await super().upsert(table, rows)

    monkeypatch.setattr(runner, "HEARTBEAT_SECONDS", 0.01)
    db = DownOnce()
    r = runner.Runner(db, local=True)  # pyright: ignore[reportArgumentType]
    # Only the keep-alive runs: nothing else is asked.
    r.procs[KEEP_ALIVE] = r._keepers[KEEP_ALIVE] = object()  # pyright: ignore[reportArgumentType]
    task = asyncio.create_task(r._beats())
    async with asyncio.timeout(10):
        while not db.written:
            await asyncio.sleep(0.01)
    task.cancel()
    assert set(db.written) == {KEEP_ALIVE}
