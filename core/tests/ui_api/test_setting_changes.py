"""Two changes of one setting at the same time both stay. A fake Db whose reads and writes give way, as real ones do."""

import asyncio
import copy
import time
import uuid
from types import SimpleNamespace

import pytest

from clark.kernel import google
from clark.kernel.db import Db
from clark.protocol import ui
from clark.ui_api import connections, devices, models, ops  # noqa: F401 - devices registers its ops


class SlowDb(Db):
    """The real `Db.setting` (its cache included) over rows in memory."""

    def __init__(self, **settings):
        self.rows, self._settings = {k.replace("__", "."): v for k, v in settings.items()}, {}

    async def one(self, table, **eq):
        value = copy.deepcopy(self.rows[eq["key"]])
        await asyncio.sleep(0.01)
        return {"value": value}

    async def select(self, table, **kw):
        return []

    async def update(self, table, values, **eq):
        self.invalidate_settings()
        await asyncio.sleep(0.01)
        self.rows[eq["key"]] = values["value"]
        return [values]

    async def rpc(self, name, **args):
        return await self.update("settings", {"value": args["p_value"]}, key=args["p_key"])


@pytest.fixture(autouse=True)
def _loop(monkeypatch):
    monkeypatch.setattr(ops, "_changing", asyncio.Lock())  # a contended lock stays with its loop


async def call(db, op: str, **args) -> None:
    out = await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), ops.Caller("d", "windows"))
    assert out.ok, out


async def test_google_accounts_connected_and_removed_together(monkeypatch):
    role = {"account": "old@x", "topic": "t"}
    db = SlowDb(google__accounts=["old@x", "gone@x"], google__pubsub=role, fcm={"account": None, "project": "p"})
    monkeypatch.setattr(google, "forget", lambda email: None)
    monkeypatch.setattr(google, "api_for", lambda email: SimpleNamespace(checked=None))
    monkeypatch.setattr(google, "finish", lambda s, q, expect, known: q["code"])
    for state in ("one", "two"):
        sign_in = google.SignIn("https://accounts.example/x", state, "v")
        connections._google[state] = (time.monotonic() + 60, (sign_in, state == "one", state == "two", None))
    await asyncio.gather(
        connections._google_done(db, {"state": "one", "code": "one@x"}),
        connections._google_done(db, {"state": "two", "code": "two@x"}),
        call(db, "google.rm", email="gone@x"),
        call(db, "google.rm", email="old@x"),
    )
    assert sorted(db.rows["google.accounts"]) == ["one@x", "two@x"]
    assert db.rows["google.pubsub"] == {"account": "one@x", "topic": "t"}  # never the removed one
    assert db.rows["fcm"] == {"account": "two@x", "project": "p"}


async def test_two_uses_of_compute_and_two_places(monkeypatch):
    db = SlowDb(compute={"llm": "CPU"}, notify__places=[{"name": "a"}], notify__home=None)
    monkeypatch.setattr(models, "_detected", list)
    monkeypatch.setattr(models.compute, "check", lambda *a: None)
    place = {"lat": 1, "lon": 2, "radius": 200}
    await asyncio.gather(
        call(db, "compute.set", use="stt", device="NPU"),
        call(db, "compute.set", use="tts", device="GPU.0"),
        call(db, "device.place.add", name="b", **place),
        call(db, "device.place.add", name="c", **place),
        call(db, "device.place.rm", name="a"),
    )
    assert db.rows["compute"] == {"llm": "CPU", "stt": "NPU", "tts": "GPU.0"}
    assert sorted(p["name"] for p in db.rows["notify.places"]) == ["b", "c"]


async def test_a_change_reads_past_the_cache():
    db = SlowDb(compute={"llm": "CPU"})
    await db.setting("compute")  # cached for five seconds
    db.rows["compute"] = {"llm": "GPU.0"}  # setup, another process
    await ops.change_setting(db, "compute", lambda v: {**v, "stt": "NPU"})
    assert db.rows["compute"] == {"llm": "GPU.0", "stt": "NPU"}
