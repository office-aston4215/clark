"""The Memory page's ops and view against memory's loopback app in-process (httpx over ASGI) and the real tables
(marker db), with a test key and fake models; and once with memory down. Every test removes what it made."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import keyring
import pytest

from clark.kernel import google
from clark.memory.server import app as server
from clark.memory.server import loopback, tools
from clark.protocol import ui
from clark.ui_api import memory as page  # also registers the ops and the views
from clark.ui_api import ops, views

KEY = "test-ui-key"
CALLER = ops.Caller(str(uuid.uuid4()), "windows")
OWNER = tools.Caller("owner", frozenset({"read", "write", "delete"}))


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


@pytest.fixture
def served(db, monkeypatch, fake_models):
    monkeypatch.setattr(keyring, "get_password", lambda service, name: KEY)
    monkeypatch.setattr(server, "loopback_key", lambda: KEY)
    app = server.loopback_app(db)
    monkeypatch.setattr(loopback, "client", lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))


async def add(db, text: str, **kw) -> str:
    out = await call(db, "mem.add", content=text, **kw)
    assert out.ok, out.message
    return out.data["id"]


@pytest.mark.db
async def test_add_search_get_confirm_rm(db, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    told = await add(db, f"{tok} is the owner's word.")
    guess = await add(db, f"{tok} guess.", epistemic_status="inference")
    try:
        found = await call(db, "mem.search", query=tok, statuses=["inference"])
        assert [r["id"] for r in found.data["results"]] == [guess]
        assert (await views.VIEWS["memory.item"].read(db, {"id": told}))["content"] == f"{tok} is the owner's word."
        assert (await call(db, "mem.confirm", id=guess)).data == {"status": "active"}
        assert (await db.select("memories", id=guess))[0]["epistemic_status"] == "confirmed_fact"
        assert (await call(db, "mem.search", query=tok, statuses=["bogus"])).code == "invalid"
    finally:
        for id_ in (told, guess):
            assert (await call(db, "mem.rm", id=id_)).ok
    assert (await call(db, "mem.rm", id=told)).code in ("not_found", "refused")
    assert await views.VIEWS["memory.item"].read(db, {"id": told}) == {"id": told, "gone": True, "document": None}


@pytest.mark.db
async def test_doc_resolve_and_the_review(db, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    text = " ".join(f"Sentence {i} about {tok}." for i in range(150))
    doc = await call(db, "mem.doc", title="notes", text=text)
    first, second = await add(db, f"{tok} Mina lives in Busan."), await add(db, f"{tok} Mina lives in Daegu.")
    try:
        assert doc.ok and doc.data["id"]
        piece = (await db.select("memories", document_id=doc.data["id"]))[0]["id"]
        assert (await views.VIEWS["memory.item"].read(db, {"id": piece}))["document"]["title"] == "notes"
        assert (await views.VIEWS["memory.item"].read(db, {"id": first}))["document"] is None
        pair = (
            await db.insert(
                "contradictions", {"memory_a": first, "memory_b": second, "kind": "conflict", "reason": tok}
            )
        )["id"]
        review = (await views.VIEWS["memory"].read(db, {}))["review"]
        assert any(c["id"] == pair for c in review)
        resolved = await call(db, "mem.resolve", pair=pair, keep=second, note="moved")
        assert resolved.ok and (await db.select("memories", id=first))[0]["status"] == "superseded"
        assert (await call(db, "mem.resolve", pair=pair, keep=second)).code == "refused"
    finally:
        for id_ in (first, second, doc.data["id"]):
            await db.rpc("memory_delete", p_id=id_)


async def test_memory_down(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(keyring, "get_password", lambda service, name: KEY)
    monkeypatch.setattr(loopback, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    out = await call(None, "mem.search", query="anything")
    assert (out.code, out.message) == ("failed", loopback.NOT_RUNNING)


@pytest.mark.db
async def test_problems_and_retry(db, monkeypatch):
    monkeypatch.setattr(loopback, "call", lambda *a: _down())
    tok = f"zq{uuid.uuid4().hex[:12]}"
    id_ = (
        await db.rpc(
            "memory_write", p={"content": f"{tok} problem probe", "epistemic_status": "inference", "writer": "owner"}
        )
    )["id"]
    try:
        await db.update("memory_processing", {"claimed_by": "ui-test", "claimed_at": "now"}, item_id=id_, stage="embed")
        await db.rpc("memory_failed", p_claim="ui-test", p_id=id_, p_problem=f"{tok} boom")
        view = await views.VIEWS["memory"].read(db, {})
        assert view["review"] is None and view["review_problem"] == loopback.NOT_RUNNING
        (row,) = [p for p in view["problems"] if p["id"] == id_]
        assert row["retry_at"] and row["problem"] == f"{tok} boom"
        assert (await call(db, "mem.retry", id=id_)).data == {"count": 1}
        (row,) = [p for p in (await views.VIEWS["memory"].read(db, {}))["problems"] if p["id"] == id_]
        assert row["retry_at"] is None
    finally:
        await db.rpc("memory_delete", p_id=id_)


async def _down() -> dict:
    return {"error": loopback.NOT_RUNNING}


@pytest.mark.db
async def test_clients(db, monkeypatch):
    monkeypatch.setattr(loopback, "call", lambda *a: _down())
    client_id = str(uuid.uuid4())
    await db.insert("mem_clients", {"client_id": client_id, "client_name": "Test client"})
    try:
        assert (await call(db, "client.rights", client_id=client_id, rights=["delete", "read"])).ok
        (c,) = [c for c in (await views.VIEWS["memory"].read(db, {}))["clients"] if c["client_id"] == client_id]
        assert c["rights"] == ["read", "delete"]
        for bad in (["admin"], []):
            assert (await call(db, "client.rights", client_id=client_id, rights=bad)).code == "invalid"
        assert (await call(db, "client.rights", client_id=str(uuid.uuid4()), rights=["read"])).code == "not_found"
        assert (await call(db, "client.rm", client_id=client_id)).ok
        assert (await call(db, "client.rm", client_id=client_id)).code == "not_found"
    finally:
        await db.delete("mem_clients", client_id=client_id)


@pytest.mark.db
async def test_sources(db, tmp_path, monkeypatch):
    monkeypatch.setattr(loopback, "call", lambda *a: _down())
    folder = tmp_path / f"docs-{uuid.uuid4().hex[:6]}"
    (folder / "inner").mkdir(parents=True)
    made = await call(db, "ingest.add", target=str(folder))
    assert made.ok, made.message
    src = made.data["id"]
    try:
        await db.insert(
            "ingest_files",
            {
                "source_id": src,
                "key": str(folder / "x.hwp"),
                "version": "1:1",
                "problem": "Legacy .hwp files are not supported; save it.",
            },
        )
        await db.insert("ingest_files", {"source_id": src, "key": str(folder / "a.txt"), "version": "1:1"})
        (s,) = [s for s in (await views.VIEWS["memory"].read(db, {}))["sources"] if s["id"] == src]
        assert (s["kind"], s["location"], s["read"], len(s["unreadable"])) == ("local", str(folder), 1, 1)
        for target, account, words in (
            (str(folder), None, "already a source"),
            (str(folder / "inner"), None, "overlaps"),
            (str(tmp_path / "missing"), None, "not a folder"),
            ("drive:abc", None, "needs the Google account"),
            (str(folder), "a@b.c", "only for drive"),
        ):
            out = await call(db, "ingest.add", target=target, account=account)
            assert words in out.message, out.message
        assert (await call(db, "ingest.rescan", id=src)).data == {"count": 1}
        assert len(await db.select("audit_log", action="ingest.add", target=str(folder))) == 1
        assert (await call(db, "ingest.rm", id=src)).ok
        assert (await call(db, "ingest.rm", id=src)).code == "not_found"
    finally:
        await db.rpc("ingest_source_rm", p_id=src)


def test_cloud():
    now = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
    midnight = datetime(2026, 12, 20, tzinfo=UTC)
    at = lambda h: (now - timedelta(hours=h)).isoformat()
    entities = [
        {"id": "me", "name": "I", "type": "person", "aliases": []},
        {"id": "mk", "name": "Minsu Kim", "type": "person", "aliases": ["minsu"]},
        {"id": "cr", "name": "Contract review", "type": "project", "aliases": []},
        {"id": "lone", "name": "Nobody", "type": "topic", "aliases": []},
    ]
    memories = [
        {"id": f"m{i}", "writer": "owner" if i < 3 else "agent:mail", "created_at": at(h)}
        for i, h in enumerate((0.5, 2, 30, 40, 50))
    ]
    links = [
        {"memory_id": m, "entity_id": e}
        for m, e in (("m0", "mk"), ("m0", "me"), ("m1", "cr"), ("m1", "mk"), ("m2", "mk"), ("m3", "me"), ("gone", "me"))
    ]
    relations = [
        {"subject_id": "mk", "object_id": "cr"},
        {"subject_id": "me", "object_id": "mk"},
        {"subject_id": "mk", "object_id": "mk"},
        {"subject_id": "cr", "object_id": "lone"},
    ]
    pairs = [
        {"kind": "conflict", "memory_a": "m1", "memory_b": "m4"},
        {"kind": "stale", "memory_a": "m2", "memory_b": None},
    ]
    out = page.cloud(entities, links, memories, relations, pairs, now, midnight)
    assert out["nodes"] == [
        {"id": "me", "name": "I", "type": "person", "count": 2, "owner": True, "recent": 1},
        {
            "id": "mk",
            "name": "Minsu Kim",
            "type": "person",
            "count": 3,
            "aliases": ["minsu"],
            "recent": 1,
            "conflicts": 1,
        },
        {"id": "cr", "name": "Contract review", "type": "project", "count": 1, "conflicts": 1},
    ]
    assert out["links"] == [[0, 1], [1, 2]]
    assert (out["memories"], out["review"], out["loose"]) == (5, 2, 1)  # m4 is about nobody
    assert out["today"]["count"] == 2
    assert [(m["id"], m["writer"], m["new"], m["conflict"]) for m in out["today"]["last"]] == [
        ("m0", "owner", True, False),
        ("m1", "owner", False, True),
    ]


def test_cloud_holds_everyone():
    now = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
    entities = [{"id": f"e{i}", "name": f"N{i:04}", "type": "topic", "aliases": []} for i in range(1200)]
    memories = [{"id": f"m{i}", "writer": "owner", "created_at": now.isoformat()} for i in range(1200)]
    links = [{"memory_id": f"m{i}", "entity_id": f"e{i}"} for i in range(1200)]
    out = page.cloud(entities, links, memories, [{"subject_id": "e0", "object_id": "e1199"}], [], now, now)
    assert (len(out["nodes"]), out["links"], out["loose"]) == (1200, [[0, 1199]], 0)
    assert (out["today"]["count"], len(out["today"]["last"])) == (1200, 5)


@pytest.mark.db
async def test_cloud_view_entity_and_dismiss(db, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    first, second = await add(db, f"{tok} one."), await add(db, f"{tok} two.")
    entity = (await db.insert("entities", {"name": f"{tok} Mina", "type": "person"}))["id"]
    other = (await db.insert("entities", {"name": f"{tok} Old", "type": "person"}))["id"]
    try:
        await db.insert("memory_entities", {"memory_id": first, "entity_id": entity})
        view = await views.VIEWS["memory.cloud"].read(db, {})
        assert view["memories"] >= 2 and view["today"]["count"] >= 2
        await db.insert("memory_entities", {"memory_id": second, "entity_id": other})
        await db.insert(
            "relations", {"subject_id": entity, "predicate": "knows", "object_id": other, "memory_id": first}
        )
        await db.rpc("memory_supersede", p_id=second, p_by=first)
        got = await views.VIEWS["memory.entity"].read(db, {"id": entity})
        assert [n["count"] for n in got["neighbors"]] == [0]  # its only memory is superseded
        assert got["relations"] == 1
        await db.update("relations", {"memory_id": second}, subject_id=entity)  # only the superseded memory says so
        after = await views.VIEWS["memory.entity"].read(db, {"id": entity})
        assert (after["relations"], after["neighbors"]) == (0, [])
        await db.delete("entities", id=other)
        assert [m["id"] for m in got["memories"]] == [first] and got["memories"][0]["new"]
        assert (await call(db, "mem.entity_edit", id=entity, add_aliases=[f"{tok} M"])).ok
        assert [e["id"] for e in (await call(db, "mem.entities", name_contains=tok)).data["entities"]] == [entity]
        (found,) = [r for r in (await call(db, "mem.search", query=tok)).data["results"] if r["id"] == first]
        assert found["about"] == [f"{tok} Mina"] and found["entities"] == [entity] and found["writer"] == "owner"
        pair = (await db.insert("contradictions", {"memory_a": first, "memory_b": second, "kind": "conflict"}))["id"]
        await db.rpc("memory_recheck", p_ids=[first])
        assert (await db.one("memories", id=first))["status"] == "contested"
        assert (await call(db, "mem.dismiss", pair=pair)).ok
        assert (await db.one("memories", id=first))["status"] == "active"  # both hold: neither is contested
        assert (await call(db, "mem.dismiss", pair=pair)).code == "not_found"
        assert (await call(db, "mem.entity_rm", id=entity)).ok
    finally:
        await db.delete("entities", id=entity)
        await db.delete("entities", id=other)
        for id_ in (first, second):
            await db.rpc("memory_delete", p_id=id_)


@pytest.mark.db
async def test_a_document_counts_apart_and_waits_until_it_is_read(db, monkeypatch, served):
    before, was = await views.VIEWS["memory.cloud"].read(db, {}), (await views.VIEWS["memory"].read(db, {}))["waiting"]
    tok = f"zq{uuid.uuid4().hex[:12]}"
    fact = await add(db, f"{tok} fact.")
    doc = (await call(db, "mem.doc", title=tok, text=f"{tok} piece.")).data["id"]
    try:
        after = await views.VIEWS["memory.cloud"].read(db, {})
        assert (after["memories"] - before["memories"], after["documents"] - before["documents"]) == (1, 1)
        assert after["today"]["count"] - before["today"]["count"] == 1
        assert (await views.VIEWS["memory"].read(db, {}))["waiting"] == was + 2  # nothing extracts in this test
        await db.update("memory_processing", {"problem": "boom"}, item_id=fact, stage="extract")
        await db.update("memory_processing", {"problem": "boom"}, item_id=fact, stage="embed")
        assert (await views.VIEWS["memory"].read(db, {}))["waiting"] == was + 1  # a problem is listed, not waiting
    finally:
        for id_ in (fact, doc):
            await db.rpc("memory_delete", p_id=id_)


@pytest.mark.db
async def test_an_outdated_memory_stays_but_is_not_current(db, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    old, other = await add(db, f"{tok} works on floor 3."), await add(db, f"{tok} likes tea.")
    try:
        stale = (await db.insert("contradictions", {"memory_a": old, "kind": "stale", "reason": tok}))["id"]
        pair = (await db.insert("contradictions", {"memory_a": old, "memory_b": other, "kind": "duplicate"}))["id"]
        assert (await call(db, "mem.outdated", pair=pair)).code == "not_found"  # only a stale item
        assert (await call(db, "mem.outdated", pair=stale)).ok
        (row,) = await db.select("memories", id=old)
        assert (row["status"], row["superseded_by"]) == ("superseded", None)
        assert (await db.select("contradictions", id=stale))[0]["resolved_at"]
        found = (await call(db, "mem.search", query=tok)).data["results"]
        assert [r["id"] for r in found] == [other]
        assert (await call(db, "mem.outdated", pair=stale)).code == "not_found"
    finally:
        for id_ in (old, other):
            await db.rpc("memory_delete", p_id=id_)


@pytest.mark.db
async def test_a_replaced_memory_asks_nothing_and_comes_back_with_its_conflict(db, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    old, other = await add(db, f"{tok} works on floor 3."), await add(db, f"{tok} works on floor 5.")
    new = None
    status = lambda id_: db.one("memories", columns="status", id=id_)
    try:
        pair = (await db.insert("contradictions", {"memory_a": old, "memory_b": other, "kind": "conflict"}))["id"]
        await db.rpc("memory_recheck", p_ids=[old, other])
        new = (await call(db, "mem.add", content=f"{tok} works on floor 4.", supersedes=old)).data["id"]
        assert (await db.one("contradictions", id=pair))["resolution"] == "superseded"
        assert (await status(other))["status"] == "active"
        item = await views.VIEWS["memory.item"].read(db, {"id": new})
        assert item["replaced"] and not (await views.VIEWS["memory.item"].read(db, {"id": other}))["replaced"]
        assert (await call(db, "mem.rm", id=new)).ok
        assert [(await status(i))["status"] for i in (old, other)] == ["contested", "contested"]
        assert (await db.one("contradictions", id=pair))["resolved_at"] is None
        assert (await call(db, "mem.rm", id=old)).ok
        assert (await status(other))["status"] == "active"  # nothing contradicts it any more
    finally:
        for id_ in filter(None, (new, old, other)):
            await db.rpc("memory_delete", p_id=id_)


@pytest.mark.db
async def test_a_document_that_waits_is_one_entry(db, monkeypatch, served):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    doc = (
        await call(db, "mem.doc", title=tok, text="\n\n".join(f"{tok} {i} " + "word " * 400 for i in range(4)))
    ).data["id"]
    try:
        pieces = await db.select("memories", document_id=doc)
        assert len(pieces) > 1
        for p in pieces:
            await db.update("memory_processing", {"problem": "boom"}, item_id=p["id"], stage="embed")
        mine = [p for p in (await views.VIEWS["memory"].read(db, {}))["problems"] if tok in p["title"]]
        assert [(p["id"], p["title"], p["problem"]) for p in mine] == [(doc, tok, "boom")]
        assert (await call(db, "mem.retry", id=doc)).data == {"count": len(pieces)}
    finally:
        await db.rpc("memory_delete", p_id=doc)


class Drive:
    """A Google account whose Drive answers `pages`, or refuses with `error`."""

    def __init__(self, pages=(), error=None):
        self.answers, self.error, self.asked = pages, error, []

    async def pages(self, url, params):
        self.asked.append(params["q"])
        if self.error:
            raise self.error
        for p in self.answers:
            yield p


class Accounts:
    async def setting(self, key):
        return ["me@example.com"] if key == "google.accounts" else None


async def test_drive_folders_are_listed_by_name(monkeypatch):
    drive = Drive([{"files": [{"id": "f1", "name": "Notes"}]}, {"files": [{"id": "f2"}]}, {}])
    monkeypatch.setattr(google, "api_for", lambda email: drive)
    out = await call(Accounts(), "ingest.drive_folders", account="me@example.com")
    assert out.data == {"folders": [{"id": "f1", "name": "Notes"}, {"id": "f2", "name": "f2"}]}
    assert (await call(Accounts(), "ingest.drive_folders", account="me@example.com", parent="a' or 'b")).ok
    assert drive.asked[0].startswith("'root' in parents") and drive.asked[1].startswith("'a\\' or \\'b' in parents")
    assert (await call(Accounts(), "ingest.drive_folders", account="you@example.com")).code == "not_found"


async def test_drive_folders_say_why_they_did_not_come(monkeypatch):
    for error, code, words in (
        (google.NotConnected("not_connected"), "refused", "Connect it again"),
        (google.GoogleError("insufficientPermissions", 403), "refused", "without access to Google Drive"),
        (google.GoogleError("notFound", 404), "failed", "notFound"),
        (httpx.ConnectError("x"), "failed", "did not answer"),
    ):
        monkeypatch.setattr(google, "api_for", lambda email, e=error: Drive(error=e))
        out = await call(Accounts(), "ingest.drive_folders", account="me@example.com")
        assert out.code == code and words in out.message
