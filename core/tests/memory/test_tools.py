"""The memory tools against the real functions (marker db), with fake models: no embedding exists yet, so search finds
rows lexically. Every test deletes what it wrote."""

import re
import uuid
from pathlib import Path

import httpx
import pytest
from postgrest.exceptions import APIError

from clark.documents import chunking
from clark.kernel import db as db_module
from clark.kernel.compute import ModelsMissing
from clark.memory.server import tools
from clark.memory.server.contracts import NO_OWNER_MESSAGE
from clark.memory.server.tools import Caller, Refused

ALL = frozenset({"read", "write", "delete"})
OWNER = Caller("owner", ALL)
CLIENT = Caller("client:test-client", frozenset({"read", "write"}))
CORE = Caller("agent:core", ALL | {"confirm"})


@pytest.fixture
async def written(db, fake_models):
    """Ids to delete at the end (memories or documents)."""
    ids: list[str] = []
    yield ids
    for id_ in reversed(ids):
        await db.rpc("memory_delete", p_id=id_)


def token() -> str:
    return f"zq{uuid.uuid4().hex[:12]}"


async def write(db, written, caller, **args) -> str:
    if caller.writer.startswith("agent:"):
        args.setdefault("category", "work")
    out = await tools.call(db, caller, "memory_write", args)
    written.append(out["id"])
    return out["id"]


def test_chunk_overlaps_and_cuts_at_a_sentence_end():
    text = ("A short sentence here. " * 100).strip()
    parts = tools.chunk(text)
    assert all(len(p) <= chunking.CHUNK for p in parts)
    assert all(p.endswith(". ") for p in parts[:-1])  # cut after a sentence end inside the last 120 characters
    assert parts[1].startswith(parts[0][-chunking.OVERLAP :])
    assert tools.chunk("short") == ["short"]


@pytest.mark.db
async def test_write_then_search_finds_it_lexically(db, written, fake_models, monkeypatch):
    tok = token()

    async def rerank(db, query, texts):  # the token's rows score highest, so other memories never push them out
        fake_models.reranked.append(texts)
        return [1.0 if tok in t else 0.0 for t in texts]

    monkeypatch.setattr(fake_models, "rerank", rerank)
    a = await write(
        db, written, OWNER, content=f"The owner keeps {tok} in the blue box.", epistemic_status="owner_statement"
    )
    b = await write(db, written, OWNER, content=f"{tok} was bought in Seoul.", epistemic_status="external_info")
    out = await tools.call(db, OWNER, "memory_search", {"query": tok})
    ids = [r["id"] for r in out["results"]]
    assert set(ids[:2]) == {a, b}
    scores = [r["rerank_score"] for r in out["results"]]
    assert scores == sorted(scores, reverse=True)  # reranked: best first
    assert len(fake_models.reranked) == 1 and len(fake_models.reranked[0]) <= tools.RERANK_CANDIDATES
    (row,) = [r for r in out["results"] if r["id"] == a]
    assert "fulltext" in row["ranks"] and "vector" not in row["ranks"]  # no embedding yet


@pytest.mark.db
async def test_read_only_caller_refused(db, written):
    reader = Caller("agent:t-reader", frozenset({"read"}))
    for name, args in [
        ("memory_write", {"content": "x", "epistemic_status": "inference", "category": "work"}),
        ("document_write", {"title": "t", "text": "x"}),
        ("memory_delete", {"id": str(uuid.uuid4())}),
        ("entity_merge", {"from": str(uuid.uuid4()), "into": str(uuid.uuid4())}),
    ]:
        with pytest.raises(Refused, match="^memory (write|delete) is not granted to agent:t-reader$"):
            await tools.call(db, reader, name, args)
    assert (await tools.call(db, reader, "entity_list", {"name_contains": token()})) == {"entities": []}


REFUSED = "Only the owner writes confirmed_fact. Write owner_statement with quotes_owner when you quote the owner"
AGENT = Caller("agent:t-writer", ALL)


@pytest.mark.db
async def test_agent_confirmed_fact_refused(db, written):
    with pytest.raises(Refused, match=REFUSED + "; otherwise external_info or inference.$"):
        await tools.call(
            db, AGENT, "memory_write", {"content": token(), "epistemic_status": "confirmed_fact", "category": "work"}
        )
    with pytest.raises(Refused, match=REFUSED):  # an explicit false is no quote
        await tools.call(
            db,
            AGENT,
            "memory_write",
            {"content": token(), "epistemic_status": "confirmed_fact", "category": "work", "quotes_owner": False},
        )


@pytest.mark.db
@pytest.mark.parametrize(
    "args",
    [
        {"epistemic_status": "owner_statement"},
        {"epistemic_status": "owner_statement", "quotes_owner": True},
        {"epistemic_status": "confirmed_fact", "quotes_owner": True},
    ],
)
async def test_only_core_quotes_the_owner(db, written, args):
    for caller, stored in ((CORE, "owner_statement"), (AGENT, "inference"), (CLIENT, "inference")):
        id_ = await write(db, written, caller, content=f"{token()} the owner said so", **args)
        assert (await tools.call(db, caller, "memory_get", {"id": id_}))["epistemic_status"] == stored


@pytest.mark.db
async def test_owner_confirmed_fact_kept(db, written):
    id_ = await write(db, written, OWNER, content=f"{token()} is a fact", epistemic_status="confirmed_fact")
    assert (await tools.call(db, OWNER, "memory_get", {"id": id_}))["epistemic_status"] == "confirmed_fact"


@pytest.mark.db
async def test_client_confirmed_fact_refused_with_new_text(db, written):
    tok = token()
    with pytest.raises(Refused, match=REFUSED):
        await tools.call(db, CLIENT, "memory_write", {"content": tok, "epistemic_status": "confirmed_fact"})
    id_ = await write(
        db,
        written,
        CLIENT,
        content=f"{tok} a client's memory",
        epistemic_status="owner_statement",
        source_uri="https://example.com/a",
    )
    row = await tools.call(db, CLIENT, "memory_get", {"id": id_})
    assert (row["epistemic_status"], row["writer"], row["source"]) == (
        "inference",
        "client:test-client",
        {"uri": "https://example.com/a"},
    )


async def test_epistemic_status_is_required_of_every_caller():
    assert tools.TOOLS["memory_write"][1]["required"] == ["content", "epistemic_status", "category"]
    assert tools.OPEN_WRITE_SCHEMA["required"] == ["content", "epistemic_status"]
    for caller in (OWNER, CLIENT, Caller("agent:t-writer", ALL)):
        with pytest.raises(Refused, match="'epistemic_status' is a required property"):
            # refused before any database use
            await tools.call(None, caller, "memory_write", {"content": "x", "category": "work"})


@pytest.mark.db
async def test_supersedes_hides_the_old_row(db, written):
    tok = token()
    old = await write(db, written, OWNER, content=f"{tok} lives in Busan.", epistemic_status="owner_statement")
    new = await write(
        db, written, OWNER, content=f"{tok} lives in Seoul.", epistemic_status="owner_statement", supersedes=old
    )
    found = [r["id"] for r in (await tools.call(db, OWNER, "memory_search", {"query": tok}))["results"]]
    assert new in found and old not in found
    every = (await tools.call(db, OWNER, "memory_search", {"query": tok, "include_superseded": True}))["results"]
    assert {r["id"]: r["status"] for r in every if r["id"] in (old, new)} == {old: "superseded", new: "active"}


@pytest.mark.db
async def test_document_write_chunks(db, written, monkeypatch):
    monkeypatch.setattr(db_module, "PAGE_ROWS", 2)  # the chunks are read over several pages
    tok = token()
    text = " ".join(f"Sentence {i} about {tok}." for i in range(150))
    out = await tools.call(db, OWNER, "document_write", {"title": f"doc {tok}", "text": text, "uri": "file:///d.txt"})
    written.append(out["id"])
    doc = await tools.call(db, OWNER, "document_get", {"id": out["id"]})
    assert [c["content"] for c in doc["chunks"]] == tools.chunk(text) and len(doc["chunks"]) > 1
    assert [c["id"] for c in doc["chunks"]] == out["memories"]
    assert {c["epistemic_status"] for c in doc["chunks"]} == {"external_info"}
    assert (doc["title"], doc["uri"], doc["writer"]) == (f"doc {tok}", "file:///d.txt", "owner")


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ({"query": "x", "colour": "red"}, "invalid arguments for memory_search: Additional properties are not allowed"),
        ({"query": "x", "limit": "10"}, "invalid arguments for memory_search: limit: '10' is not of type 'integer'"),
        ({"limit": 3}, "invalid arguments for memory_search: 'query' is a required property"),
    ],
)
async def test_arguments_checked_against_the_schema(args, text):
    with pytest.raises(Refused) as e:
        await tools.call(None, OWNER, "memory_search", args)  # refused before any model or database use
    assert str(e.value).startswith(text)


@pytest.mark.parametrize(
    "error",
    [
        APIError({"code": "42P01", "message": "relation memories_secret does not exist"}),
        httpx.ConnectError("C:\\Users\\secret\\path refused"),
        ModelsMissing(Path("C:/Users/secret/models")),
    ],
)
async def test_internal_errors_are_hidden(error, caplog):
    class BrokenDb:
        async def rpc(self, name, **args):
            raise error

    with pytest.raises(Refused) as e:
        await tools.call(
            BrokenDb(), OWNER, "memory_write", {"content": "private body", "epistemic_status": "inference"}
        )
    assert str(e.value) == tools.INTERNAL
    assert "secret" not in caplog.text and "private body" not in caplog.text
    assert f"tool memory_write failed: {type(error).__name__}" in caplog.text


@pytest.mark.db
async def test_entity_names_are_matched_literally(db):
    tok = token()
    alias = f'{tok},"x"}}'
    rows = [
        await db.insert("entities", {"name": f"{tok} a*b", "type": "other", "aliases": [alias]}),
        await db.insert("entities", {"name": f"{tok} aQQb", "type": "other"}),
    ]
    try:
        got = await tools.call(db, OWNER, "entity_get", {"name": alias})
        assert got["id"] == rows[0]["id"] and got["relations"] == [] and got["memories"] == []
        listed = await tools.call(db, OWNER, "entity_list", {"name_contains": f"{tok} A*B"})
        assert [e["id"] for e in listed["entities"]] == [rows[0]["id"]]
    finally:
        for row in rows:
            await db.delete("entities", id=row["id"])


@pytest.mark.db
async def test_entity_get_by_name_skips_merged_entities_and_refuses_an_ambiguous_name(db, written):
    tok = token()
    kept = await db.insert("entities", {"name": f"{tok} Mina", "type": "person"})
    gone = await db.insert("entities", {"name": f"{tok} Mina Kim", "type": "person", "aliases": [f"{tok} MK"]})
    memory = await write(db, written, OWNER, content=f"{tok} Mina Kim lives in Busan.", epistemic_status="inference")
    await db.insert("memory_entities", {"memory_id": memory, "entity_id": gone["id"]})
    rows = [kept, gone]
    try:
        assert (await tools.call(db, OWNER, "entity_merge", {"from": gone["id"], "into": kept["id"]})) == {
            "merged": gone["id"],
            "into": kept["id"],
        }
        for name in (f"{tok} Mina Kim", f"{tok} MK"):  # the merged row keeps its name; the kept one has it as an alias
            got = await tools.call(db, OWNER, "entity_get", {"name": name})
            assert got["id"] == kept["id"] and got["memories"] == [memory]
        rows.append(await db.insert("entities", {"name": f"{tok} Mina", "type": "place"}))
        with pytest.raises(Refused, match="give its id") as e:
            await tools.call(db, OWNER, "entity_get", {"name": f"{tok} Mina"})
        assert kept["id"] in str(e.value) and rows[2]["id"] in str(e.value)
    finally:
        await db.delete("memory_entities", memory_id=memory)
        for row in reversed(rows):
            await db.delete("entities", id=row["id"])


@pytest.mark.db
async def test_search_limit_is_never_cut_by_the_legs(db, written, fake_models):
    """Every leg takes at least `limit` candidates: 60 rows found by full text and trigram alone all come back."""
    tok = token()
    ids = [
        await write(db, written, OWNER, content=f"{tok} leg probe {i}", epistemic_status="inference") for i in range(60)
    ]
    out = (await tools.call(db, OWNER, "memory_search", {"query": tok, "limit": 60}))["results"]
    assert {r["id"] for r in out} == set(ids)


@pytest.mark.db
async def test_conflicts_listed_in_chunks(db, written, monkeypatch):
    """Every open conflict with both memories, oldest first, however many ids the memories take (chunks of 2 here)."""
    monkeypatch.setattr(tools, "ID_CHUNK", 2)
    tok = token()
    ids = [await write(db, written, OWNER, content=f"{tok} claim {i}", epistemic_status="inference") for i in range(6)]
    for a, b in zip(ids[::2], ids[1::2], strict=True):
        await db.insert("contradictions", {"memory_a": a, "memory_b": b, "kind": "conflict", "reason": f"{tok} {a}"})
    ours = [
        c
        for c in (await tools.call(db, OWNER, "memory_conflicts", {}))["conflicts"]
        if (c.get("reason") or "").startswith(tok)
    ]
    assert [(c["a"]["id"], c["b"]["id"]) for c in ours] == list(zip(ids[::2], ids[1::2], strict=True))
    assert ours[0]["a"]["content"] == f"{tok} claim 0"


async def _zeros(db, query, texts):
    return [0.0] * len(texts)


@pytest.mark.db
async def test_search_reads_every_page(db, written, fake_models, monkeypatch):
    """memory_search's rows come in pages (here of 2, as PostgREST cuts at max_rows): all of them, in order."""
    tok = token()
    ids = [
        await write(db, written, OWNER, content=f"{tok} page probe {i}", epistemic_status="inference") for i in range(5)
    ]
    # the same arguments the tool sends (the query vector too: it adds a ranking leg), so only paging differs
    embedding = await fake_models.query(db, tok)
    whole = await db.rpc("memory_search", p={"query_text": tok, "query_embedding": embedding, "limit": 20})
    monkeypatch.setattr(db_module, "PAGE_ROWS", 2)
    monkeypatch.setattr(fake_models, "rerank", _zeros)  # every score equal: the fused order stays
    out = (await tools.call(db, OWNER, "memory_search", {"query": tok, "limit": 20}))["results"]  # = whole's limit
    assert [r["id"] for r in out] == [r["id"] for r in whole] and set(ids) <= {r["id"] for r in out}


def _scored(scores: dict[str, float], calls: list | None = None):
    async def rerank(db, query, texts):
        if calls is not None:
            calls.append(texts)
        return [next((v for k, v in scores.items() if k in t), 0.0) for t in texts]

    return rerank


@pytest.mark.db
async def test_min_score_drops_low_rerank(db, written, fake_models, monkeypatch):
    tok = token()
    high = await write(db, written, OWNER, content=f"{tok} high", epistemic_status="inference")
    await write(db, written, OWNER, content=f"{tok} low", epistemic_status="inference")
    monkeypatch.setattr(fake_models, "rerank", _scored({"high": 0.9, "low": 0.1}))
    out = (await tools.call(db, OWNER, "memory_search", {"query": tok, "min_score": 0.5}))["results"]
    assert [r["id"] for r in out] == [high]


def test_search_schema_takes_documents_enum():
    valid = tools.VALIDATORS["memory_search"]
    assert valid.is_valid(
        {
            "query": "x",
            "documents": "only",
            "hops": 0,
            "min_score": 0.5,
            "mode": "any",
            "statuses": ["inference"],
            "writers": ["agent:"],
        }
    )
    assert not valid.is_valid({"query": "x", "documents": "bogus"})
    assert not valid.is_valid({"query": "x", "hops": -1})
    assert not valid.is_valid({"query": "x", "min_score": 1.5})


async def test_only_with_time_filter_refused():
    with pytest.raises(Refused) as e:
        await tools.call(None, OWNER, "memory_search", {"query": "x", "documents": "only", "after": "2026-01-01"})
    assert str(e.value) == (
        "after and before apply to memories, not document chunks; drop them or use documents: include."
    )


@pytest.mark.db
async def test_resolve_tool(db, written):
    """memory_resolve keeps one side, supersedes the other, stores the note and refuses a second resolve."""
    tok = token()
    a = await write(db, written, OWNER, content=f"{tok} claim a", epistemic_status="inference")
    b = await write(db, written, OWNER, content=f"{tok} claim b", epistemic_status="inference")
    pair = (await db.insert("contradictions", {"memory_a": a, "memory_b": b, "kind": "conflict", "reason": tok}))["id"]
    with pytest.raises(Refused, match="neither side"):
        await tools.call(db, OWNER, "memory_resolve", {"contradiction_id": pair, "keep": str(uuid.uuid4())})
    out = await tools.call(db, OWNER, "memory_resolve", {"contradiction_id": pair, "keep": b, "note": "b is newer"})
    assert out["kept"] == b and out["superseded"] == a
    rows = await db.select("memories", id=a)
    assert rows[0]["status"] == "superseded" and rows[0]["superseded_by"] == b
    assert (await db.select("contradictions", id=pair))[0]["resolution"] == "b is newer"
    with pytest.raises(Refused, match="already resolved"):
        await tools.call(db, OWNER, "memory_resolve", {"contradiction_id": pair, "keep": a})
    with pytest.raises(Refused, match="memory write is not granted to agent:x"):
        await tools.call(
            db, Caller("agent:x", frozenset({"read"})), "memory_resolve", {"contradiction_id": pair, "keep": a}
        )


@pytest.mark.db
async def test_resolve_client_cannot_supersede_owner_memory(db, written):
    tok = token()
    mine = await write(db, written, OWNER, content=f"{tok} owner word", epistemic_status="confirmed_fact")
    theirs = await write(db, written, CLIENT, content=f"{tok} client word", epistemic_status="inference")
    pair = (await db.insert("contradictions", {"memory_a": theirs, "memory_b": mine, "kind": "conflict"}))["id"]
    with pytest.raises(Refused, match="only the owner can supersede"):
        await tools.call(db, CLIENT, "memory_resolve", {"contradiction_id": pair, "keep": theirs})
    assert (await db.select("memories", id=mine))[0]["status"] == "active"
    out = await tools.call(db, OWNER, "memory_resolve", {"contradiction_id": pair, "keep": theirs})
    assert out["superseded"] == mine  # the owner may resolve anything


@pytest.mark.db
async def test_conflicts_list_duplicate_pairs_with_kind(db, written):
    tok = token()
    a = await write(db, written, OWNER, content=f"{tok} one", epistemic_status="inference")
    b = await write(db, written, CLIENT, content=f"{tok} two", epistemic_status="inference")
    pair = (await db.insert("contradictions", {"memory_a": a, "memory_b": b, "kind": "duplicate", "reason": tok}))["id"]
    ours = [c for c in (await tools.call(db, OWNER, "memory_conflicts", {}))["conflicts"] if c["id"] == pair]
    assert [c["kind"] for c in ours] == ["duplicate"]


@pytest.mark.db
async def test_resolve_refuses_a_superseded_keep(db, written):
    tok = token()
    a = await write(db, written, OWNER, content=f"{tok} a", epistemic_status="inference")
    b = await write(db, written, OWNER, content=f"{tok} b", epistemic_status="inference")
    pair = (await db.insert("contradictions", {"memory_a": a, "memory_b": b, "kind": "duplicate"}))["id"]
    await write(db, written, OWNER, content=f"{tok} c", epistemic_status="inference", supersedes=a)
    with pytest.raises(Refused, match="already resolved"):  # replacing `a` closed its pairs
        await tools.call(db, OWNER, "memory_resolve", {"contradiction_id": pair, "keep": a})
    assert (await db.select("memories", id=b))[0]["status"] == "active"


def _entity(type_: str, name: str) -> dict:
    return {"type": type_, "name": name}


@pytest.mark.db
async def test_relation_add_and_rm(db, written, fake_models):
    tok = token()
    made: list[str] = []
    try:
        out = await tools.call(
            db,
            AGENT,
            "relation_add",
            {
                "subject": _entity("person", f"{tok} Mina"),
                "predicate": "works_at",
                "object": _entity("organization", f"{tok} Acme"),
            },
        )
        made += [out["subject_id"], out["object_id"]]
        written.append(out["memory_id"])
        assert out["added"] is True and fake_models.embedded == [[f"{tok} Mina", f"{tok} Acme"]]
        memory = await tools.call(db, AGENT, "memory_get", {"id": out["memory_id"]})
        assert (memory["content"], memory["epistemic_status"], memory["writer"]) == (
            f"{tok} Mina works_at {tok} Acme",
            "inference",
            "agent:t-writer",
        )
        assert [r["id"] for r in memory["relations"]] == [out["id"]]
        again = await tools.call(
            db,
            OWNER,
            "relation_add",
            {
                "subject": _entity("person", f"{tok} mina"),
                "predicate": "works_at",
                "object": _entity("organization", f"{tok} ACME"),
            },
        )
        assert (again["id"], again["added"]) == (out["id"], False)
        with pytest.raises(Refused, match="invalid arguments for relation_add: predicate"):
            await tools.call(
                db,
                AGENT,
                "relation_add",
                {
                    "subject": _entity("person", f"{tok} Mina"),
                    "predicate": "Works At",
                    "object": _entity("organization", f"{tok} Acme"),
                },
            )
        assert await tools.call(db, AGENT, "relation_rm", {"id": out["id"]}) == {"deleted": True}
        assert (await tools.call(db, AGENT, "memory_get", {"id": out["memory_id"]}))["relations"] == []
        assert await tools.call(db, AGENT, "relation_rm", {"id": out["id"]}) == {"deleted": False}
    finally:
        for id_ in made:
            await db.delete("entities", id=id_)


@pytest.mark.db
async def test_relation_by_the_owner_is_an_owner_statement(db, written, fake_models):
    tok = token()
    out = await tools.call(
        db,
        OWNER,
        "relation_add",
        {
            "subject": _entity("person", f"{tok} Jun"),
            "predicate": "lives_in",
            "object": _entity("place", f"{tok} Busan"),
        },
    )
    written.append(out["memory_id"])
    try:
        assert (await tools.call(db, OWNER, "memory_get", {"id": out["memory_id"]}))[
            "epistemic_status"
        ] == "owner_statement"
    finally:
        for id_ in (out["subject_id"], out["object_id"]):
            await db.delete("entities", id=id_)


@pytest.mark.db
async def test_entity_edit_and_rm(db, fake_models):
    tok = token()
    mina = await db.insert("entities", {"name": f"{tok} Mina", "type": "person", "aliases": [f"{tok} MK"]})
    other = await db.insert("entities", {"name": f"{tok} Minsu", "type": "person"})
    husk = await db.insert("entities", {"name": f"{tok} Mina K", "type": "person"})
    try:
        out = await tools.call(
            db, AGENT, "entity_edit", {"id": mina["id"], "name": f"{tok} Mina Kim", "remove_aliases": [f"{tok} MK"]}
        )
        assert (out["name"], out["aliases"]) == (f"{tok} Mina Kim", [f"{tok} Mina"])
        assert fake_models.embedded == [[f"{tok} Mina Kim"]]
        assert (await db.select("entities", columns="embedding", id=mina["id"]))[0]["embedding"] is not None
        with pytest.raises(Refused, match="merge instead"):
            await tools.call(db, AGENT, "entity_edit", {"id": other["id"], "add_aliases": [f"{tok} mina"]})
        await tools.call(db, OWNER, "entity_merge", {"from": husk["id"], "into": mina["id"]})
        assert await tools.call(db, AGENT, "entity_rm", {"id": mina["id"]}) == {"deleted": True}
        assert await db.select("entities", in_={"id": [mina["id"], husk["id"]]}) == []  # the merged one went too
        assert await tools.call(db, AGENT, "entity_rm", {"id": mina["id"]}) == {"deleted": False}
    finally:
        for row in (mina, other, husk):
            await db.delete("entities", id=row["id"])


@pytest.mark.db
async def test_entity_rm_is_one_statement(db):
    """The entity and those merged into it go in one request: nothing can fail between two."""
    tok = token()
    kept = await db.insert("entities", {"name": f"{tok} kept", "type": "person"})
    merged = await db.insert("entities", {"name": f"{tok} merged", "type": "person", "merged_into": kept["id"]})
    other = await db.insert("entities", {"name": f"{tok} other", "type": "person"})
    sent = []

    async def seen(request):
        sent.append(request.method)

    hooks = db.client.postgrest.session.event_hooks
    db.client.postgrest.session.event_hooks = {"request": [seen]}
    try:
        assert await tools.call(db, AGENT, "entity_rm", {"id": kept["id"]}) == {"deleted": True}
        assert sent == ["DELETE"]
        # the id goes into a filter expression: anything but an id is refused, not read as more filter
        for bad in (f"{kept['id']},name.like.{tok}*", "x", ""):
            with pytest.raises(Refused):
                await tools.call(db, AGENT, "entity_rm", {"id": bad})
        assert sent == ["DELETE"]
        assert [e["id"] for e in await db.select("entities", in_={"id": [r["id"] for r in (kept, merged, other)]})] == [
            other["id"]
        ]
    finally:
        db.client.postgrest.session.event_hooks = hooks
        for row in (merged, kept, other):
            await db.delete("entities", id=row["id"])


async def test_edit_tools_need_their_rights():
    reader = Caller("agent:t-reader", frozenset({"read"}))
    writer = Caller("agent:t-writer", frozenset({"read", "write"}))
    with pytest.raises(Refused, match="^memory write is not granted to agent:t-reader$"):
        await tools.call(None, reader, "entity_edit", {"id": str(uuid.uuid4()), "name": "x"})
    for name in ("relation_rm", "entity_rm"):
        with pytest.raises(Refused, match="^memory delete is not granted to agent:t-writer$"):
            await tools.call(None, writer, name, {"id": str(uuid.uuid4())})


CORE = Caller("agent:core", ALL | {"confirm"})


@pytest.mark.db
async def test_memory_confirm_needs_the_owners_message(db, written):
    tok = token()
    id_ = await write(db, written, AGENT, content=f"{tok} the meeting is on Friday", epistemic_status="inference")
    with pytest.raises(Refused, match=f"^{re.escape(NO_OWNER_MESSAGE)}$"):
        await tools.call(db, CORE, "memory_confirm", {"id": id_})
    with pytest.raises(Refused, match="^memory confirm is not granted to agent:t-writer$"):
        await tools.call(db, AGENT, "memory_confirm", {"id": id_, "message_id": str(uuid.uuid4())})
    core = await db.core()
    said = await db.insert("messages", {"to_agent": core["id"], "body": f"{tok} yes, Friday"})
    try:
        assert await tools.call(db, CORE, "memory_confirm", {"id": id_, "message_id": said["id"]}) == {
            "id": id_,
            "status": "active",
        }
        assert (await tools.call(db, OWNER, "memory_get", {"id": id_}))["epistemic_status"] == "confirmed_fact"
    finally:
        await db.delete("message_content", id=said["id"])


@pytest.mark.db
async def test_stale_item_listed_shown_and_kept(db, written):
    tok = token()
    uri = f"file:///{tok}/plan.txt"
    written.append(
        (await tools.call(db, OWNER, "document_write", {"title": f"{tok} plan", "text": "one", "uri": uri}))["id"]
    )
    id_ = await write(
        db, written, AGENT, content=f"{tok} the plan says Friday", epistemic_status="inference", source_uri=uri
    )
    await tools.call(db, OWNER, "document_write", {"title": f"{tok} plan", "text": "two", "uri": uri})
    (item,) = [
        c for c in (await tools.call(db, OWNER, "memory_conflicts", {}))["conflicts"] if c["a"] and c["a"]["id"] == id_
    ]
    assert (item["kind"], item["reason"], item["b"]) == ("stale", f"source changed: {tok} plan", None)
    (mark,) = (await tools.call(db, OWNER, "memory_get", {"id": id_}))["marks"]
    assert (mark["kind"], mark["other"]) == ("stale", None)
    out = await tools.call(db, AGENT, "memory_resolve", {"contradiction_id": item["id"], "keep": id_})
    assert (out["kept"], out["superseded"]) == (id_, None)
    assert (await tools.call(db, OWNER, "memory_get", {"id": id_}))["marks"] == []
