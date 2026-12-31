"""The providers' model lists: what a read stores, what it says of an Agent whose model left, what the tab shows."""

import asyncio
import collections
import contextlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.kernel.keys import Key, NoKey
from clark.protocol import ui
from clark.providers import codex
from clark.ui_api import catalog, ops


class Tables:
    """`model_lists` and `agents` in memory: the calls `refresh` makes."""

    def __init__(self, *agents: dict):
        self.agents = [{"id": str(i), "model_gone": None} | a for i, a in enumerate(agents)]
        self.lists: dict[str, dict] = {}

    async def select(self, table, columns="*", **eq):
        return self.agents if table == "agents" else [r for r in [self.lists.get(eq["provider"])] if r]

    async def upsert(self, table, row):
        self.lists[row["provider"]] = row

    async def update(self, table, values, id, **read):
        next(a for a in self.agents if a["id"] == id).update(values)


def answers(monkeypatch, *ids: str, whole: bool = True, complete: bool = True, error: Exception | None = None):
    async def read(db, provider):
        if error:
            raise error
        return [catalog.model(i, i) for i in ids], whole, complete

    monkeypatch.setattr(catalog, "_read", read)


async def test_an_added_model_is_new_and_a_lost_one_stops_its_agent(monkeypatch):
    db = Tables(
        {"model": {"provider": "openai", "model": "gpt-6-sol"}},
        {"model": {"provider": "openai", "model": "gpt-6-sol", "base_url": "http://h"}},
    )
    answers(monkeypatch, "gpt-6-sol", "gpt-6-luna")
    assert await catalog.refresh(db, "openai")
    assert [m["seen"] for m in db.lists["openai"]["models"]] == [None, None]  # the first list: nothing in it is new
    answers(monkeypatch, "gpt-6.3-astra", "gpt-6-luna")
    assert await catalog.refresh(db, "openai")
    assert [bool(m["seen"]) for m in db.lists["openai"]["models"]] == [True, False]
    assert [bool(a["model_gone"]) for a in db.agents] == [True, False]  # another server's model is not in this list
    answers(monkeypatch, "gpt-6-sol")
    await catalog.refresh(db, "openai")
    assert db.agents[0]["model_gone"] is None


async def test_a_failed_read_keeps_the_list_and_a_short_list_marks_nothing(monkeypatch):
    db = Tables({"model": {"provider": "anthropic", "model": "claude-opus-5-5"}})
    answers(monkeypatch, "claude-opus-5-5")
    await catalog.refresh(db, "anthropic")
    answers(monkeypatch, error=ConnectionError("secret in the text"))
    assert not await catalog.refresh(db, "anthropic")
    kept = db.lists["anthropic"]
    assert kept["models"][0]["id"] == "claude-opus-5-5" and kept["read_at"] and kept["error"] == "ConnectionError"
    answers(monkeypatch, "claude-opus-5-6", whole=False)
    await catalog.refresh(db, "anthropic")
    assert db.agents[0]["model_gone"] is None and db.lists["anthropic"]["models"][0]["seen"] is None
    answers(monkeypatch, error=NoKey("anthropic"))
    before = db.lists["anthropic"]
    assert not await catalog.refresh(db, "anthropic") and db.lists["anthropic"] is before


def test_the_card_shows_the_newest_of_each_line():
    now = datetime(2026, 12, 22, tzinfo=UTC)
    had = [
        {"id": i, "name": i, "context": None, "seen": s}
        for i, s in (
            ("gpt-6.3-astra", (now - timedelta(days=1)).isoformat()),
            ("gpt-6.2-sol", None),
            ("gpt-6.2-astra", (now - timedelta(days=15)).isoformat()),
        )
    ]
    out = catalog.shown(had, now, lambda m: "later" if m == "gpt-6.2-sol" else None)
    assert [(m["first"], m["new"], m["until"]) for m in out["models"]] == [
        (True, True, None),
        (True, False, "later"),
        (False, False, None),
    ]
    assert out["new_since"] == had[0]["seen"]


@pytest.mark.parametrize(
    ("id_", "line"),
    [("gpt-6.3-astra", "gpt-astra"), ("claude-opus-4-5-20251101", "claude-opus"), ("gemini-3-pro", "gemini-pro")],
)
def test_a_line_is_the_id_without_versions(id_, line):
    assert catalog.line(id_) == line


def keys(monkeypatch, provider: str, **answer) -> list[str]:
    """The provider's keys by id, in order, and what each one's read gives: ids, or an exception. A key named `token`
    is a subscription token. Returns the ids of the keys marked broken."""
    broken: list[str] = []

    class Store:
        def __init__(self, db):
            pass

        async def usable(self, p):
            return [Key(i, p, "token" if i == "token" else "api_key", i) for i in answer if i not in broken]

        async def mark_broken(self, key, code):
            broken.append(key.id)

    async def read(key, value):
        if isinstance(got := answer[key.id], Exception):
            raise got
        return [catalog.model(i, i) for i in got], not (provider == "anthropic" and key.kind == "token")

    monkeypatch.setattr(catalog, "KeyStore", Store)
    monkeypatch.setattr(catalog, "has_value", lambda key: True)
    monkeypatch.setattr(catalog, "secret", lambda name: "value")
    monkeypatch.setitem(catalog.READERS, provider, read)
    return broken


def ids(db, provider: str) -> list[str]:
    return [m["id"] for m in db.lists[provider]["models"]]


def agents_on(provider: str, *names: str) -> "Tables":
    return Tables(*({"model": {"provider": provider, "model": n}} for n in names))


async def test_a_list_is_the_union_of_the_keys_and_a_failed_key_marks_and_loses_nothing(monkeypatch):
    db = agents_on("openai", "a", "b")
    keys(monkeypatch, "openai", one=["a"], two=["b", "a"])
    assert await catalog.refresh(db, "openai")
    assert ids(db, "openai") == ["a", "b"]
    seen = db.lists["openai"]["models"]
    keys(monkeypatch, "openai", one=ConnectionError("x"), two=["a", "c"])
    assert not await catalog.refresh(db, "openai")  # stored, but to be read again soon
    assert ids(db, "openai") == ["a", "c", "b"] and db.lists["openai"]["whole"]
    assert db.lists["openai"]["models"][2] == seen[1] and db.lists["openai"]["models"][1]["seen"]
    assert [a["model_gone"] for a in db.agents] == [None, None]
    keys(monkeypatch, "openai", one=["a"], two=["c"])
    await catalog.refresh(db, "openai")
    assert ids(db, "openai") == ["a", "c"] and [bool(a["model_gone"]) for a in db.agents] == [False, True]
    keys(monkeypatch, "openai", one=ConnectionError("x"), two=["b"])
    await catalog.refresh(db, "openai")
    assert db.agents[1]["model_gone"] is None  # back in what was read: cleared by any read


async def test_a_list_read_waits_for_the_keys_other_read_and_the_wait_is_not_its_time(monkeypatch):
    keys(monkeypatch, "openai", held=["a"])
    monkeypatch.setattr(catalog, "READ_SECONDS", 0.05)
    async with catalog.alone("held", 60):
        waiting = asyncio.create_task(catalog._read(None, "openai"))
        await asyncio.sleep(0.2)  # longer than the read's own time
        assert not waiting.done()
    models_, _, complete = await asyncio.wait_for(waiting, 5)
    assert [m["id"] for m in models_] == ["a"] and complete


async def test_a_token_that_answers_while_the_api_key_fails_keeps_the_baseline(monkeypatch):
    db = agents_on("anthropic", "old", "short")
    keys(monkeypatch, "anthropic", token=["short"], one=["old", "new"])
    await catalog.refresh(db, "anthropic")
    assert ids(db, "anthropic") == ["old", "new"]  # a whole list: the token is not read
    baseline = db.lists["anthropic"]["models"]
    db.lists["anthropic"]["read_at"] = long_ago = "2026-01-01T00:00:00+00:00"
    keys(monkeypatch, "anthropic", token=["short"], one=ConnectionError("x"))
    assert not await catalog.refresh(db, "anthropic")
    assert db.lists["anthropic"]["models"] == baseline and db.lists["anthropic"]["whole"]
    assert not db.lists["anthropic"]["failed_at"] and db.lists["anthropic"]["read_at"] == long_ago  # the list shown
    keys(monkeypatch, "anthropic", token=["short"], one=["old"])
    assert await catalog.refresh(db, "anthropic")
    assert [a["model_gone"] for a in db.agents] == [None, None]  # `short` was never in a whole list


async def test_codexs_list_never_says_a_model_is_gone(monkeypatch, tmp_path):
    """The real reader over a fake app-server: Codex answers with its bundled list when it cannot fetch the server's."""
    answer: list[str] = []

    class Rpc:
        def __init__(self, transport):
            pass

        async def request(self, method, params):
            return {"data": [{"model": i} for i in answer]} if method == "model/list" else {}

        async def notify(self, method):
            pass

        async def close(self):
            pass

    async def start(home, cwd, store="file"):
        return None

    monkeypatch.setattr(codex.AppServer, "start", start)
    monkeypatch.setattr(codex, "Rpc", Rpc)
    monkeypatch.setattr(catalog, "codex_home", lambda key_id: tmp_path / key_id)
    real = catalog.READERS["openai"]
    keys(monkeypatch, "openai", one=[])  # the key store and keyring fakes
    monkeypatch.setitem(catalog.READERS, "openai", real)
    db = agents_on("openai", "server-only")

    async def read(*ids_: str):
        answer[:] = ids_
        assert await catalog.refresh(db, "openai")  # complete: every key answered

    await read("server-only", "bundled")
    await read("bundled")
    assert db.agents[0]["model_gone"] is None and ids(db, "openai") == ["bundled"] and not db.lists["openai"]["whole"]
    db.agents[0]["model_gone"] = "2026-12-22T00:00:00+00:00"
    await read("server-only", "bundled")
    assert db.agents[0]["model_gone"] is None and db.lists["openai"]["models"][0]["seen"]  # new ones still show


async def test_an_empty_answer_is_a_failed_read_of_its_key(monkeypatch):
    db = agents_on("openai", "a")
    keys(monkeypatch, "openai", one=["a"], two=["b"])
    await catalog.refresh(db, "openai")
    keys(monkeypatch, "openai", one=[], two=["b"])
    assert not await catalog.refresh(db, "openai")
    assert ids(db, "openai") == ["b", "a"] and db.agents[0]["model_gone"] is None
    keys(monkeypatch, "openai", one=[], two=[])
    assert not await catalog.refresh(db, "openai")
    assert db.lists["openai"]["error"] == "ValueError" and ids(db, "openai") == ["b", "a"]


async def test_an_incomplete_read_is_repeated_after_again_and_the_op_succeeds(monkeypatch):
    db, clock = Tables(), [0.0]
    keys(monkeypatch, "openai", one=ConnectionError("x"), two=["a"])
    out = await ops.run(
        db,
        ui.Call(request=uuid.uuid4(), op="catalog.refresh", args={"provider": "openai"}),
        ops.Caller(str(uuid.uuid4()), "android"),
    )
    assert out.ok and ids(db, "openai") == ["a"]
    ready(monkeypatch, {"openai": {"one", "two"}})
    monkeypatch.setattr(catalog, "monotonic", lambda: clock[0])
    reads, real = [], catalog.refresh

    async def counted(db, provider):
        done = await real(db, provider)
        reads.append(done)
        return done

    monkeypatch.setattr(catalog, "refresh", counted)
    async with keeping(db):
        await spin(lambda: len(reads) == 1)
        clock[0] += catalog.AGAIN
        await spin(lambda: len(reads) == 2)
    assert reads == [False, False]


async def test_a_short_baseline_is_not_made_whole_by_a_partial_read(monkeypatch):
    db = agents_on("anthropic", "short")
    keys(monkeypatch, "anthropic", token=["short"])
    await catalog.refresh(db, "anthropic")
    keys(monkeypatch, "anthropic", one=ConnectionError("x"), two=["a"])
    await catalog.refresh(db, "anthropic")
    assert ids(db, "anthropic") == ["a", "short"] and not db.lists["anthropic"]["whole"]
    keys(monkeypatch, "anthropic", two=["a"])
    await catalog.refresh(db, "anthropic")
    assert db.agents[0]["model_gone"] is None


async def test_the_next_key_is_read_after_a_failure_and_a_refused_one_is_marked(monkeypatch):
    db = Tables()
    broken = keys(monkeypatch, "openai", one=catalog.Refused("no"), two=["a"])

    async def cannot(self, key, code):
        raise RuntimeError("db down")

    assert await catalog._read(db, "openai") == ([catalog.model("a", "a")], True, True) and broken == ["one"]
    keys(monkeypatch, "openai", one=catalog.Refused("no"), two=["a"])  # afresh: the first key is usable again
    monkeypatch.setattr(catalog.KeyStore, "mark_broken", cannot)
    assert (await catalog._read(db, "openai"))[0]  # a mark that cannot be written does not end the read
    keys(monkeypatch, "openai", one=ConnectionError("x"), two=["a"])
    assert (await catalog._read(db, "openai"))[2] is False
    keys(monkeypatch, "openai", one=ConnectionError("x"))
    with pytest.raises(ConnectionError):
        await catalog._read(db, "openai")


async def test_a_mark_that_fails_is_made_at_the_next_read(monkeypatch):
    db = agents_on("openai", "a")
    answers(monkeypatch, "a", "b")
    await catalog.refresh(db, "openai")

    async def down(*args, **kw):
        raise RuntimeError("db down")

    update, db.update = db.update, down
    answers(monkeypatch, "b")
    with pytest.raises(RuntimeError):
        await catalog.refresh(db, "openai")
    db.update = update
    await catalog.refresh(db, "openai")
    assert db.agents[0]["model_gone"]


async def test_a_failed_store_logs_nothing_of_the_provider_error(monkeypatch, caplog):
    db = Tables()

    async def down(table, row):
        raise RuntimeError("db down")

    db.upsert = down
    answers(monkeypatch, error=ConnectionError("SECRET-TEXT"))
    out = await ops.run(
        db,
        ui.Call(request=uuid.uuid4(), op="catalog.refresh", args={"provider": "openai"}),
        ops.Caller(str(uuid.uuid4()), "android"),
    )
    assert out.code == "failed" and "op catalog.refresh failed" in caplog.text
    ready(monkeypatch, {"openai": {"k"}})
    async with keeping(db):
        await spin(lambda: "keeping openai's model list failed (RuntimeError)" in caplog.text)
    assert "SECRET-TEXT" not in caplog.text


# --- keep: no real waits (TICK is 0, the clock is the test's)


def ready(monkeypatch, sets: dict) -> list:
    asked: list = []

    async def fake(db, provider):
        asked.append(provider)
        return frozenset(sets.get(provider, ()))

    monkeypatch.setattr(catalog, "_ready", fake)
    monkeypatch.setattr(catalog, "TICK", 0)
    return asked


async def spin(done):
    async with asyncio.timeout(5):  # a failure's bound, not a wait: a read goes through threads
        while not done():
            await asyncio.sleep(0)


@contextlib.asynccontextmanager
async def keeping(db):
    task = asyncio.create_task(catalog.keep(db))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_keep_reads_at_the_start_when_keys_change_and_after_the_wait(monkeypatch):
    sets, clock, reads, ok = {"openai": {"k"}}, [0.0], [], [True]
    asked = ready(monkeypatch, sets)
    replaced = collections.Counter()

    async def refresh(db, provider):
        reads.append(provider)
        return ok[0]

    monkeypatch.setattr(catalog, "refresh", refresh)
    monkeypatch.setattr(catalog, "monotonic", lambda: clock[0])
    monkeypatch.setattr(catalog.models, "replaced", replaced)

    async def ticks():
        n = len(asked)
        await spin(lambda: len(asked) >= n + 12)

    async with keeping(None):
        await ticks()
        assert reads == ["openai"]  # at the start; a provider with no usable key is not read
        sets["openai"] = {"k", "l"}
        await ticks()
        assert len(reads) == 2
        replaced["openai"] += 1  # the same key id with a new value
        ok[0] = False
        await ticks()
        assert len(reads) == 3
        clock[0] += catalog.AGAIN
        ok[0] = True
        await ticks()
        assert len(reads) == 4
        clock[0] += catalog.AGAIN
        await ticks()
        assert len(reads) == 4  # read well: the next one is EVERY later
        clock[0] += catalog.EVERY
        await ticks()
        assert len(reads) == 5


async def test_a_hanging_provider_does_not_stop_the_others(monkeypatch):
    reads = []
    ready(monkeypatch, {p: {"k"} for p in catalog.PROVIDERS})

    async def refresh(db, provider):
        reads.append(provider)
        if provider == "anthropic":
            await asyncio.Event().wait()
        return True

    monkeypatch.setattr(catalog, "refresh", refresh)
    async with keeping(None):
        await spin(lambda: set(reads) == set(catalog.PROVIDERS))
