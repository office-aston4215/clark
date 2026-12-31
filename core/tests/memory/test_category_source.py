"""D-GC: the category, source and sensitivity of a memory through the tools: the lists are the database's, the source is
read from who writes and in which task, and a limited Agent never meets a memory above its limit."""

import re
import uuid
from pathlib import Path

import pytest

from clark.agent import segments
from clark.kernel import permissions
from clark.memory.server import app as server
from clark.memory.server import contracts, tools
from clark.memory.server.tools import Caller, Refused

ALL = frozenset({"read", "write", "delete"})
OWNER = Caller("owner", ALL)
CLIENT = Caller("client:test-client", ALL)
AGENT = Caller("agent:t-writer", ALL)
LIMITED = Caller("agent:t-limited", ALL, sees=("normal", "personal"))


def test_contracts_match_the_database():
    """The lists of the tool contracts are those of the newest CHECK constraints, as a schema dump writes them."""
    sql = "\n".join(
        p.read_text("utf-8") for p in sorted((Path(__file__).parents[3] / "supabase/migrations").glob("*.sql"))
    )
    for constraint, values in {
        "memory_content_category_check": list(contracts.CATEGORIES),
        "memory_content_sensitivity_check": list(contracts.SENSITIVITIES),
        "memory_content_source_kind_check": contracts.SOURCE_KINDS,
        "memory_content_extraction_method_check": contracts.EXTRACTION_METHODS,
        "entities_type_check": contracts.ENTITY_TYPES,
    }.items():
        body = re.findall(rf'CONSTRAINT "{constraint}" CHECK \(\("\w+" = ANY \(ARRAY\[([^\]]*)\]\)\)\)', sql)[-1]
        assert re.findall(r"'(\w+)'", body) == values, constraint
    given = {kind for kind, _ in tools.EVENT_SOURCES.values()} | {"conversation", "agent", "owner_ui"}
    assert given <= set(contracts.SOURCE_KINDS)


def test_memory_sees():
    sees = lambda **p: permissions.memory_sees({"permissions": p})
    assert sees() is None and sees(memory="read") is None
    assert sees(memory_sensitivity="personal") == ("normal", "personal")
    assert sees(memory_sensitivity="secret_ref") == contracts.SENSITIVITIES
    for wrong in (None, "all", 3, ["sensitive"]):  # a wrong value sees the least
        assert sees(memory_sensitivity=wrong) == ("normal",)


@pytest.fixture
async def written(db, fake_models):
    ids: list[str] = []
    yield ids
    for id_ in reversed(ids):
        await db.rpc("memory_delete", p_id=id_)


async def write(db, written, caller, content, **args) -> dict:
    if caller.writer.startswith("agent:"):
        args.setdefault("category", "work")
    out = await tools.call(db, caller, "memory_write", {"content": content, "epistemic_status": "inference", **args})
    written.append(out["id"])
    return (await db.select("memories", id=out["id"]))[0]


def came(row: dict) -> tuple:
    return row["source_kind"], row["source_ref"], row["extraction_method"]


@pytest.mark.db
async def test_who_must_give_a_category(db, written):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    plain = {"content": tok, "epistemic_status": "inference"}
    with pytest.raises(Refused, match="'category' is a required property"):
        await tools.call(db, AGENT, "memory_write", plain)
    for category in ("uncategorized", "document", "gossip"):
        with pytest.raises(Refused, match="invalid arguments for memory_write: category"):
            await tools.call(db, AGENT, "memory_write", {**plain, "category": category})
    with pytest.raises(Refused, match="only the owner and Core write work rules"):
        await tools.call(db, AGENT, "memory_write", {**plain, "category": "rule"})
    assert (await write(db, written, CLIENT, f"{tok} client"))["category"] == "uncategorized"
    assert (await write(db, written, OWNER, f"{tok} app"))["category"] == "uncategorized"
    row = await write(db, written, AGENT, f"{tok} pills", category="health")
    assert (row["category"], row["sensitivity"]) == ("health", "sensitive")
    found = await tools.call(db, OWNER, "memory_search", {"query": tok, "categories": ["health"]})
    assert [(r["id"], r["category"]) for r in found["results"]] == [(row["id"], "health")]
    found = await tools.call(db, OWNER, "memory_search", {"query": tok, "source_kinds": ["owner_ui"]})
    assert [r["content"] for r in found["results"]] == [f"{tok} app"]


@pytest.mark.db
async def test_the_source_is_read_from_the_caller_and_its_task(db, written):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    core = await db.core()
    messages, events, tasks = [], [], []

    async def task(**origin) -> Caller:
        tasks.append((await db.insert("tasks", {"agent_id": core["id"], "title": tok, **origin}))["id"])
        return Caller("agent:t-writer", ALL, task=tasks[-1])

    async def event(kind: str, payload: dict, source: str | None = None) -> str:
        row = await db.insert(
            "events",
            {
                "agent_id": core["id"],
                "source": source or kind,
                "body": tok,
                "payload": payload,
                "dedup_key": f"{kind}:{tok}:{len(events)}",
            },
        )
        events.append(row["id"])
        return row["id"]

    try:
        assert came(await write(db, written, OWNER, f"{tok} 1")) == ("owner_ui", None, "owner_dictation")
        assert came(await write(db, written, CLIENT, f"{tok} 2")) == ("agent", None, "agent_write")
        assert came(await write(db, written, AGENT, f"{tok} 3")) == ("agent", None, "agent_write")
        said = await db.insert("messages", {"to_agent": core["id"], "body": tok})
        told = await db.insert(
            "messages", {"from_agent": core["id"], "to_agent": core["id"], "kind": "error", "body": tok}
        )
        messages += [said["id"], told["id"]]
        caller = await task(origin_message_id=said["id"])
        assert came(await write(db, written, caller, f"{tok} 4")) == ("conversation", said["id"], "conversation")
        caller = await task(origin_message_id=told["id"])
        assert came(await write(db, written, caller, f"{tok} 5")) == ("agent", told["id"], "agent_write")
        caller = await task()
        assert came(await write(db, written, caller, f"{tok} 6")) == ("agent", tasks[-1], "agent_write")
        for i, (kind, payload, source, want) in enumerate(
            [
                ("gmail", {"message_id": "m-1"}, None, ("email", "m-1")),
                ("calendar", {"event_id": "e-1"}, "calendar.upcoming", ("calendar", "e-1")),
                ("file_watch", {"folder": "D:\\notes", "path": "a.md"}, None, ("document", "D:\\notes\\a.md")),
                ("webhook", {}, None, ("web", None)),
                ("health", {}, None, ("device", None)),
                ("notification", {}, None, ("notification", None)),
                ("schedule", {}, None, ("agent", None)),
            ]
        ):
            id_ = await event(kind, payload, source)
            caller = await task(origin_event_id=id_)
            ref = want[1] or (caller.task if want[0] == "agent" else id_)
            assert came(await write(db, written, caller, f"{tok} e{i}")) == (want[0], ref, "agent_write"), kind
    finally:
        for id_ in tasks:
            await db.delete("tasks", id=id_)
        for id_ in events:
            await db.delete("events", id=id_)
        for id_ in messages:
            await db.delete("message_content", id=id_)


@pytest.mark.db
async def test_a_limited_agent_never_meets_a_sensitive_memory(db, written, fake_models):
    tok = f"zq{uuid.uuid4().hex[:12]}"
    seen = await write(db, written, OWNER, f"{tok} seen", category="work", epistemic_status="owner_statement")
    hidden = await write(db, written, OWNER, f"{tok} hidden", category="health", epistemic_status="owner_statement")
    entity = await db.insert("entities", {"name": f"{tok} Mina", "type": "person"})
    other = await db.insert("entities", {"name": f"{tok} Clinic", "type": "place"})
    for m in (seen, hidden):
        await db.insert("memory_entities", {"memory_id": m["id"], "entity_id": entity["id"]})
    relation = await db.insert(
        "relations",
        {"subject_id": entity["id"], "predicate": "visits", "object_id": other["id"], "memory_id": hidden["id"]},
    )
    pair = await db.insert(
        "contradictions", {"memory_a": seen["id"], "memory_b": hidden["id"], "kind": "conflict", "reason": f"{tok} why"}
    )
    try:
        for caller, count in ((AGENT, 2), (LIMITED, 1)):
            found = (await tools.call(db, caller, "memory_search", {"query": tok}))["results"]
            assert len(found) == count and seen["id"] in [r["id"] for r in found]
            assert len((await tools.call(db, caller, "memory_get", {"id": seen["id"]}))["marks"]) == count - 1
            got = await tools.call(db, caller, "entity_get", {"id": entity["id"]})
            assert (len(got["memories"]), len(got["relations"])) == (count, count - 1)
            listed = [c["id"] for c in (await tools.call(db, caller, "memory_conflicts", {}))["conflicts"]]
            assert (pair["id"] in listed) == (count == 2)
            uri = "memory://recent"
            recent = str(await tools.read_resource(db, caller, uri))
            assert (f"{tok} hidden" in recent) == (count == 2) and f"{tok} seen" in recent
        gone = f"memory {hidden['id']} not found"
        base = {"content": f"{tok} new", "epistemic_status": "inference", "category": "work"}
        for name, args, words in [
            ("memory_get", {"id": hidden["id"]}, gone),
            ("memory_delete", {"id": hidden["id"]}, gone),
            ("memory_write", {**base, "supersedes": hidden["id"]}, gone),
            (
                "relation_add",
                {
                    "subject": {"type": "person", "name": f"{tok} Mina"},
                    "predicate": "visits",
                    "object": {"type": "place", "name": f"{tok} Clinic"},
                    "memory_id": hidden["id"],
                },
                gone,
            ),
            ("memory_resolve", {"contradiction_id": pair["id"], "keep": seen["id"]}, f"pair {pair['id']} not found"),
            ("relation_rm", {"id": relation["id"]}, f"relation {relation['id']} not found"),
        ]:
            with pytest.raises(Refused, match=f"^{re.escape(words)}$"):
                await tools.call(db, LIMITED, name, args)
        assert (await db.select("memories", id=hidden["id"]))[0]["status"] == hidden["status"]
        limited = {"permissions": {"memory_sensitivity": "personal"}}
        assert f"{tok} hidden" in (await segments.bundle_text(db, {}) or "")
        text = await segments.bundle_text(db, limited) or ""
        assert f"{tok} seen" in text and f"{tok} hidden" not in text and f"{tok} why" not in text
    finally:
        await db.delete("contradictions", id=pair["id"])
        await db.delete("relations", id=relation["id"])
        await db.delete("memory_entities", entity_id=entity["id"])
        for e in (entity, other):
            await db.delete("entities", id=e["id"])


@pytest.mark.db
async def test_a_limited_agent_never_meets_an_entity_of_hidden_memories(db, written, fake_models):
    """An entity is there for a limited Agent when a memory it may see names it, by a link or a relation."""
    tok = f"zq{uuid.uuid4().hex[:12]}"
    seen = await write(db, written, OWNER, f"{tok} seen", category="work", epistemic_status="owner_statement")
    hidden = await write(db, written, OWNER, f"{tok} hidden", category="health", epistemic_status="owner_statement")
    rows = {}
    for key in ("open", "both", "related", "secret", "bare", "gone", "twin"):
        rows[key] = await db.insert(
            "entities", {"name": f"{tok} {key}", "type": "person", "aliases": [f"{tok} a-{key}"]}
        )
    ids = {key: row["id"] for key, row in rows.items()}
    await db.update("entities", {"merged_into": ids["secret"]}, id=ids["gone"])
    await db.update(
        "entities", {"name": f"{tok} open", "type": "place"}, id=ids["twin"]
    )  # hidden, with a seen one's name
    links = [(seen, "open"), (seen, "both"), (hidden, "both"), (hidden, "secret"), (hidden, "twin")]
    for memory, key in links:
        await db.insert("memory_entities", {"memory_id": memory["id"], "entity_id": ids[key]})
    for memory, key in ((seen, "related"), (hidden, "secret")):
        await db.insert(
            "relations",
            {"subject_id": ids["open"], "predicate": "knows", "object_id": ids[key], "memory_id": memory["id"]},
        )

    async def listed(caller) -> set[str]:
        return {e["id"] for e in (await tools.call(db, caller, "entity_list", {"name_contains": tok}))["entities"]}

    async def refused(name, args, words):
        with pytest.raises(Refused, match=f"^{re.escape(words)}$"):
            await tools.call(db, LIMITED, name, args)

    try:
        assert await listed(AGENT) == set(ids.values()) - {ids["gone"]}
        assert await listed(LIMITED) == {ids["open"], ids["both"], ids["related"]}
        for key in ("open", "both", "related"):
            assert (await tools.call(db, LIMITED, "entity_get", {"id": ids[key]}))["id"] == ids[key]
        # the hidden twin does not make the name ambiguous
        assert (await tools.call(db, LIMITED, "entity_get", {"name": f"{tok} open"}))["id"] == ids["open"]
        for key in ("secret", "bare", "gone", "twin"):
            assert (await tools.call(db, AGENT, "entity_get", {"id": ids[key]}))["id"] == ids[key]
            gone = f"entity {ids[key]} not found"
            await refused("entity_get", {"id": ids[key]}, gone)
            await refused("entity_edit", {"id": ids[key], "name": f"{tok} new"}, gone)
            await refused("entity_rm", {"id": ids[key]}, gone)
            await refused("entity_merge", {"from": ids[key], "into": ids["open"]}, gone)
            await refused("entity_merge", {"from": ids["open"], "into": ids[key]}, gone)
            with pytest.raises(Refused, match="not found"):
                await tools.read_resource(db, LIMITED, f"memory://entity/{ids[key]}")
        for name in ("secret", "a-secret"):
            await refused("entity_get", {"name": f"{tok} {name}"}, f"entity {tok} {name} not found")
        # a taken name does not tell whose it is
        taken = "another entity already has one of these names"
        await refused("entity_edit", {"id": ids["open"], "add_aliases": [f"{tok} a-secret"]}, taken)
        with pytest.raises(Refused, match="merge instead"):
            await tools.call(db, LIMITED, "entity_edit", {"id": ids["open"], "add_aliases": [f"{tok} a-both"]})
        after = {e["id"]: e for e in await db.select("entities", in_={"id": list(ids.values())})}
        assert after.keys() == set(ids.values()) and after[ids["secret"]]["name"] == f"{tok} secret"
        edited = await tools.call(db, LIMITED, "entity_edit", {"id": ids["open"], "add_aliases": [f"{tok} mine"]})
        assert f"{tok} mine" in edited["aliases"]
        assert await tools.call(db, LIMITED, "entity_rm", {"id": ids["related"]}) == {"deleted": True}
    finally:
        for id_ in ids.values():
            await db.delete("entities", id=id_)


@pytest.mark.db
async def test_a_limited_agents_relation_never_meets_a_hidden_entity(db, written, fake_models):
    """relation_add finds its ends by name: one that is a hidden entity is refused, unnamed. A relation a hidden memory
    holds is added anew, so that the answer does not tell of it."""
    tok = f"zq{uuid.uuid4().hex[:12]}"
    seen = await write(db, written, OWNER, f"{tok} seen", category="work", epistemic_status="owner_statement")
    hidden = await write(db, written, OWNER, f"{tok} hidden", category="health", epistemic_status="owner_statement")
    ids = {}
    for key, memory in (("open", seen), ("other", seen), ("secret", hidden)):
        row = {"name": f"{tok} {key}", "type": "person", "aliases": [f"{tok} a-{key}"]}
        ids[key] = (await db.insert("entities", row))["id"]
        await db.insert("memory_entities", {"memory_id": memory["id"], "entity_id": ids[key]})
    held = await db.insert(
        "relations",
        {"subject_id": ids["open"], "predicate": "treats", "object_id": ids["other"], "memory_id": hidden["id"]},
    )

    async def add(caller, subject, predicate, object_) -> dict:
        ends = {
            side: {"type": "person", "name": f"{tok} {name}"}
            for side, name in (("subject", subject), ("object", object_))
        }
        made = await tools.call(db, caller, "relation_add", {**ends, "predicate": predicate})
        if made["memory_id"] not in written:
            written.append(made["memory_id"])
        return made

    try:
        for subject, predicate, object_ in (
            ("open", "knows", "secret"),
            ("a-secret", "knows", "open"),
            ("new", "knows", "a-secret"),
        ):
            with pytest.raises(Refused, match="^this relation cannot be added$"):
                await add(LIMITED, subject, predicate, object_)
        assert await db.select("entities", name=f"{tok} new") == []  # nothing of a refused call stays
        assert len(await db.select("relations", subject_id=ids["open"])) == 1
        # what it made itself is its own to use again, also twice in one relation
        first = await add(LIMITED, "mine", "knows", "open")
        assert first["added"] and first["object_id"] == ids["open"]
        assert await add(LIMITED, "mine", "knows", "open") == {**first, "added": False}
        second = await add(LIMITED, "mine", "likes", "a-other")
        assert (second["subject_id"], second["object_id"]) == (first["subject_id"], ids["other"])
        assert (await add(LIMITED, "self", "knows", "self"))["added"]
        # without a limit nothing changes
        assert (await add(AGENT, "open", "treats", "other"))["id"] == held["id"]
        assert (await add(AGENT, "open", "knows", "a-secret"))["object_id"] == ids["secret"]
        own = await add(LIMITED, "open", "treats", "other")
        assert own["added"] and own["memory_id"] != hidden["id"]
        assert await add(LIMITED, "open", "treats", "other") == {**own, "added": False}
    finally:
        for row in await db.select("entities", columns="id,name"):
            if row["name"].startswith(tok):
                await db.delete("entities", id=row["id"])


@pytest.mark.db
async def test_the_loopback_caller_carries_the_agents_limit(db):
    slug = f"t-sees-{uuid.uuid4().hex[:8]}"
    await db.insert("agents", {"slug": slug, "name": "test", "permissions": {"memory_sensitivity": "normal"}})
    try:
        caller = await server.loopback_caller(db, f"agent:{slug}", "task-1")
        assert (caller.sees, caller.task) == (("normal",), "task-1")
        assert (await server.loopback_caller(db, "owner", None)).sees is None
        assert (await server.loopback_caller(db, f"agent:{slug}", {"not": "text"})).task is None
    finally:
        await db.delete("agents", slug=slug)
