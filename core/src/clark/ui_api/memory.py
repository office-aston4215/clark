"""The Memory page: search and detail through the memory process's loopback port as
`owner` (D-CD), and the review, problems, sources and clients read from the database."""

import asyncio
import contextlib
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from postgrest.exceptions import APIError
from pydantic import AwareDatetime, Field

from clark.common.files import PathRefused, inside
from clark.connectors.drive import ALL_DRIVES, DRIVE, NATIVE
from clark.kernel import google
from clark.kernel.db import Db
from clark.memory.server import loopback
from clark.memory.server.contracts import (
    CATEGORIES,
    ENTITY_TYPES,
    SENSITIVITIES,
    SOURCE_KINDS,
    STATUSES,
    WRITTEN,
)
from clark.ui_api import ops, views
from clark.ui_api.models import local_path

RIGHTS = ("read", "write", "delete")
DRIVE_TARGET = "drive:"
FOLDERS_SECONDS = 20  # GoogleApi waits and retries for long; the owner looks at the list
LAST = 5  # memories under "Today" on the Memory page
OWNER_NAMES = {"i", "me", "\ub098", "owner", "you"}  # how extraction names the owner (clark.memory.worker.extract)


async def _memory(tool: str, args: dict) -> dict:
    body = await loopback.call("owner", tool, args)
    if "error" in body:
        text = str(body["error"])
        code = "failed" if text == loopback.NOT_RUNNING else "not_found" if "not found" in text else "refused"
        raise ops.OpError(code, text)
    return body["result"]


async def _problems(db: Db) -> list[dict]:
    columns = "id,retry_at,extract_problem,created_at"
    rows = await db.select("documents", order="created_at", not_null=("extract_problem",), columns=f"{columns},title")
    pieces: dict[str, dict] = {}
    for m in await db.select(
        "memories", order="created_at", not_null=("extract_problem",), columns=f"{columns},document_id,title:content"
    ):
        if m["document_id"]:
            pieces.setdefault(m["document_id"], m)
        else:
            rows.append(m)
    # A document whose pieces wait is one entry, under the document's id and title.
    whole = {
        d["id"]: d["title"]
        for d in await _rows(db, "documents", "id", pieces.keys() - {r["id"] for r in rows}, "id,title")
    }
    rows += [pieces[d] | {"id": d, "title": title} for d, title in whole.items()]
    now = datetime.now(UTC)
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "problem": r["extract_problem"],
            "retry_at": r["retry_at"] if r["retry_at"] and datetime.fromisoformat(r["retry_at"]) > now else None,
        }
        for r in sorted(rows, key=lambda r: r["created_at"])
    ]


async def _waiting(db: Db) -> int:
    """Memories and documents not read yet and without a problem (those are listed): an embedding or extraction to come.
    A document's pieces are read with it."""
    unread = ("extracted_at", "extract_problem")
    return await ops.count(db, "memories", is_null=(*unread, "document_id")) + await ops.count(
        db, "documents", is_null=unread
    )


async def _current(db: Db, columns: str = "id") -> list[dict]:
    """The memories that hold now: not superseded, and not the pieces of documents.
    ponytail: every row, paged; count in SQL when the page gets slow."""
    rows = await db.select("memories", is_null=("document_id",), columns=f"{columns},status")
    return [m for m in rows if m["status"] != "superseded"]


async def _superseded(db: Db) -> set[str]:
    return {m["id"] for m in await db.select("memories", columns="id", status="superseded")}


async def _sources(db: Db) -> list[dict]:
    """Each source with how many of its files were read and the ones that could not be."""
    bad = await db.select("ingest_files", columns="source_id,key,title,problem", order="key", not_null=("problem",))
    out = []
    for s in await db.select("ingest_sources", order="created_at"):
        mine = [{k: f[k] for k in ("key", "title", "problem")} for f in bad if f["source_id"] == s["id"]]
        out.append(
            {k: s[k] for k in ("id", "kind", "location", "account", "enabled", "problem")}
            | {
                "read": await ops.count(db, "ingest_files", column="source_id", source_id=s["id"]) - len(mine),
                "unreadable": mine,
                "checked_at": s["cursor"].get("checked_at"),
                "name": s["cursor"].get("name"),  # a Drive folder's, as it was picked; its location is an id
            }
        )
    return out


async def _view(db: Db, args: dict) -> dict:
    """The review comes from the memory process (memory_conflicts); down, it is null with the reason."""
    body = await loopback.call("owner", "memory_conflicts", {})
    review = body["result"]["conflicts"] if "result" in body else None
    if review:
        await _review_details(db, review)
    clients = await db.select("mem_clients", order="created_at")
    used = await asyncio.gather(*(_last_used(db, c["client_id"]) for c in clients))
    return {
        "review": review,
        "review_problem": body.get("error"),
        "problems": await _problems(db),
        "waiting": await _waiting(db),
        "sources": await _sources(db),
        "clients": [
            {k: c[k] for k in ("client_id", "client_name", "rights", "created_at")} | {"last_used": at}
            for c, at in zip(clients, used, strict=True)
        ],
    }


async def _rows(db: Db, table: str, column: str, ids, columns: str = "*") -> list[dict]:
    """Rows whose `column` is one of `ids`, 100 ids a request (a URL stays far below the 8 KB request-line limit)."""
    ids = sorted(set(ids))
    return [
        r
        for i in range(0, len(ids), 100)
        for r in await db.select(table, columns=columns, in_={column: ids[i : i + 100]})
    ]


async def _details(db: Db, memories: list[dict]) -> None:
    """Adds each memory's writer, time, the document it is from (a piece of it, or a fact read in it), its `entities`
    (ids) and `about`: their names, the owner's left out."""
    rows = {
        m["id"]: m
        for m in await _rows(
            db, "memories", "id", [m["id"] for m in memories], "id,writer,created_at,document_id,derived_from"
        )
    }
    links = await _rows(db, "memory_entities", "memory_id", [m["id"] for m in memories])
    entities = {
        e["id"]: e for e in await _rows(db, "entities", "id", [x["entity_id"] for x in links], "id,name,aliases")
    }
    for m in memories:
        row = rows.get(m["id"], {})
        m |= {
            "writer": row.get("writer"),
            "created_at": row.get("created_at"),
            "document_id": row.get("document_id") or row.get("derived_from"),
        }
        m["entities"] = [x["entity_id"] for x in links if x["memory_id"] == m["id"]]
        m["about"] = [
            entities[x["entity_id"]]["name"]
            for x in links
            if x["memory_id"] == m["id"] and x["entity_id"] in entities and not _is_owner(entities[x["entity_id"]])
        ]


async def _review_details(db: Db, review: list[dict]) -> None:
    """Each side's writer, time and entities; each item's `about`: the first entity its first memory names."""
    await _details(db, [s for c in review for s in (c["a"], c["b"]) if s])
    for c in review:
        c["about"] = next(iter(c["a"]["about"]), None) if c["a"] else None


async def _last_used(db: Db, client_id: str) -> str | None:
    """The client's newest memory call (the MCP app audits each one as `mem.call`). One query a client, each reading
    one row: a single query over every client would read every call they ever made."""
    rows = await ops.newest(db, "audit_log", "at", 1, columns="at", action="mem.call", target=client_id)
    return rows[0]["at"] if rows else None


# Only Realtime tables wake a watch (contradictions, ingest_files and mem_clients are not): read again each 30 s too.
views.VIEWS["memory"] = views.ViewSpec(("memory_processing", "documents", "ingest_sources"), _view, every=30)


def _is_owner(entity: dict) -> bool:
    return any(n.casefold() in OWNER_NAMES for n in [entity["name"], *(entity.get("aliases") or [])])


def cloud(
    entities: list[dict],
    links: list[dict],
    memories: list[dict],
    relations: list[dict],
    pairs: list[dict],
    now: datetime,
    midnight: datetime,
) -> dict:
    """The Memory map (boards W-30a, A-30a): everyone and everything a current memory is about, largest first (the owner
    before all), each with its memory count, those learned in the last hour and its open conflicts; the relations among
    them; the memories about nobody (`loose`, `loose_recent` of them new); today's newest. Rows as the tables give them;
    `memories` are the ones not superseded. A node leaves out what is false, zero or empty: there is one per entity, and
    the view goes to the phone. ponytail: the whole map in one answer (some 100 bytes a node); send only what changed if
    it passes a megabyte."""
    when = {m["id"]: datetime.fromisoformat(m["created_at"]) for m in memories}
    names = {e["id"]: e for e in entities}
    by_entity: dict[str, set[str]] = defaultdict(set)
    about: dict[str, list[str]] = defaultdict(list)
    for link in links:
        if link["memory_id"] in when and link["entity_id"] in names:
            by_entity[link["entity_id"]].add(link["memory_id"])
            about[link["memory_id"]].append(link["entity_id"])
    ranked = sorted(by_entity, key=lambda e: (-len(by_entity[e]), names[e]["name"], e))
    owner = next((e for e in ranked if _is_owner(names[e])), None)
    ranked.sort(key=lambda e: e != owner)  # stable: the rest stay by size
    hour = now - timedelta(hours=1)
    new = {m for m, at in when.items() if at > hour}
    conflicts = [{p["memory_a"], p["memory_b"]} for p in pairs if p["kind"] == "conflict"]
    disputed = {m for c in conflicts for m in c}

    def node(e: str) -> dict:
        more = {
            "owner": e == owner,
            "aliases": names[e].get("aliases"),
            "recent": len(by_entity[e] & new),
            "conflicts": sum(1 for c in conflicts if c & by_entity[e]),
        }
        return {"id": e, "name": names[e]["name"], "type": names[e]["type"], "count": len(by_entity[e])} | {
            k: v for k, v in more.items() if v
        }

    index = {e: i for i, e in enumerate(ranked)}
    linked = {
        tuple(sorted((index[r["subject_id"]], index[r["object_id"]])))
        for r in relations
        if r["subject_id"] in index and r["object_id"] in index and r["subject_id"] != r["object_id"]
    }
    today = sorted((m for m in memories if when[m["id"]] >= midnight), key=lambda m: when[m["id"]], reverse=True)
    return {
        "memories": len(memories),
        "review": len(pairs),
        "nodes": [node(e) for e in ranked],
        "links": [list(pair) for pair in sorted(linked)],
        "loose": sum(1 for m in when if m not in about),
        "loose_recent": sum(1 for m in new if m not in about),
        "today": {
            "count": len(today),
            "last": [
                {
                    "id": m["id"],
                    "writer": m["writer"],
                    "created_at": m["created_at"],
                    "document_id": m.get("derived_from"),
                    "new": m["id"] in new,
                    "conflict": m["id"] in disputed,
                }
                for m in today[:LAST]
            ],
        },
    }


async def _cloud(db: Db, args: dict) -> dict:
    now = datetime.now(UTC)
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)  # Core's day
    memories = await _current(db, "id,writer,created_at,derived_from")
    gone = await _superseded(db)
    out = cloud(
        await db.select("entities", is_null=("merged_into",), columns="id,name,type,aliases"),
        await db.select("memory_entities", columns="memory_id,entity_id"),
        memories,
        [
            r
            for r in await db.select("relations", columns="id,subject_id,object_id,memory_id")
            if r["memory_id"] not in gone
        ],
        await db.select("contradictions", is_null=("resolved_at",), columns="id,kind,memory_a,memory_b"),
        now,
        midnight,
    )
    out["documents"] = await ops.count(db, "documents")
    last = out["today"]["last"]
    text = {m["id"]: m["content"] for m in await _rows(db, "memories", "id", [m["id"] for m in last], "id,content")}
    for m in last:
        m["content"] = text.get(m["id"], "")
    return out


# The map's own view: the page opens on it; review, problems, sources and clients stay in `memory`.
views.VIEWS["memory.cloud"] = views.ViewSpec(("memory_processing", "documents"), _cloud, every=30)


class Search(ops.Args):
    query: str = Field(min_length=1)
    limit: int = Field(10, ge=1, le=100)
    after: AwareDatetime | None = None
    before: AwareDatetime | None = None
    include_superseded: bool = False
    statuses: list[Literal[tuple(STATUSES)]] | None = None  # pyright: ignore[reportInvalidTypeForm] - a tuple of literals
    writers: list[str] | None = None  # a trailing colon is a prefix, e.g. agent:
    categories: list[Literal[tuple(CATEGORIES)]] | None = None  # pyright: ignore[reportInvalidTypeForm]
    source_kinds: list[Literal[tuple(SOURCE_KINDS)]] | None = None  # pyright: ignore[reportInvalidTypeForm]
    documents: Literal["include", "exclude", "only"] | None = None
    hops: int | None = Field(None, ge=0)
    min_score: float | None = Field(None, ge=0, le=1)
    any_words: bool = False


@ops.op("mem.search", Search, wakes=False)
async def mem_search(db: Db, args: Search, caller: ops.Caller) -> dict:
    p = args.model_dump(exclude_none=True, exclude={"any_words"}, mode="json")
    if args.any_words:
        p["mode"] = "any"
    results = (await _memory("memory_search", p))["results"]
    await _details(db, results)  # the page shows who and what each is about, and where it came from
    return {"results": results}


class Add(ops.Args):
    content: str = Field(min_length=1)
    epistemic_status: Literal[tuple(STATUSES)] = "owner_statement"  # pyright: ignore[reportInvalidTypeForm]
    category: Literal[tuple(WRITTEN)] | None = None  # pyright: ignore[reportInvalidTypeForm] - none: the extractor gives one
    sensitivity: Literal[SENSITIVITIES] | None = None  # pyright: ignore[reportInvalidTypeForm] - none: the category's own
    occurred_at: str | None = None  # ISO date or time
    supersedes: str | None = None


@ops.op("mem.add", Add)
async def mem_add(db: Db, args: Add, caller: ops.Caller) -> dict:
    out = await _memory("memory_write", args.model_dump(exclude_none=True))
    return {"id": out["id"]}


class Doc(ops.Args):
    title: str = Field(min_length=1)
    text: str = Field(min_length=1)


@ops.op("mem.doc", Doc)
async def mem_doc(db: Db, args: Doc, caller: ops.Caller) -> dict:
    """A document from text the app sends (it reads a file, or the owner pastes it)."""
    out = await _memory("document_write", {"title": args.title, "text": args.text})
    return {"id": out["id"]}


@ops.op("mem.rm", ops.Id)
async def mem_rm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    if not (await _memory("memory_delete", {"id": args.id}))["deleted"]:
        raise ops.not_found("Memory or document", args.id)
    return {}


@ops.op("mem.confirm", ops.Id)
async def mem_confirm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    return {"status": (await _memory("memory_confirm", {"id": args.id}))["status"]}


class Resolve(ops.Args):
    pair: str
    keep: str
    note: str | None = None


@ops.op("mem.resolve", Resolve)
async def mem_resolve(db: Db, args: Resolve, caller: ops.Caller) -> dict:
    p = {"contradiction_id": args.pair, "keep": args.keep, **({"note": args.note} if args.note else {})}
    await _memory("memory_resolve", p)
    return {}


class Pair(ops.Args):
    pair: str
    note: str | None = None


@ops.op("mem.dismiss", Pair)
async def mem_dismiss(db: Db, args: Pair, caller: ops.Caller) -> dict:
    """A conflict both of whose sides hold, or a duplicate that is not one: the item is closed, nothing superseded, and
    each side is contested only while another conflict of it is open."""
    pair = await db.one("contradictions", columns="kind,memory_a,memory_b", id=args.pair)
    if (
        pair is None
        or pair["kind"] == "stale"
        or not await db.update(
            "contradictions",
            {"resolved_at": datetime.now(UTC).isoformat(), "resolution": args.note or "kept both"},
            is_null=("resolved_at",),
            id=args.pair,
        )
    ):
        raise ops.not_found("Open conflict or duplicate", args.pair)
    await db.rpc("memory_recheck", p_ids=[pair["memory_a"], pair["memory_b"]])
    await ops.audit(db, caller, "memory.dismiss", args.pair)
    return {}


@ops.op("mem.outdated", Pair)
async def mem_outdated(db: Db, args: Pair, caller: ops.Caller) -> dict:
    """What a stale item's memory says no longer holds: it stays, superseded by nothing, and is no longer current.
    Superseded first: if closing the item then fails, it is still open and the owner can press again."""
    item = await db.one("contradictions", columns="kind,memory_a,resolved_at", id=args.pair)
    if item is None or item["kind"] != "stale" or item["resolved_at"]:
        raise ops.not_found("Open stale item", args.pair)
    await db.rpc("memory_supersede", p_id=item["memory_a"], p_by=None)
    await db.rpc(
        "memory_resolve", p_id=args.pair, p_keep=item["memory_a"], p_note=args.note or "outdated", p_writer="owner"
    )
    await ops.audit(db, caller, "memory.outdated", item["memory_a"])
    return {}


async def _found(tool: str, args: dict) -> dict:
    """What memory has under the watch's id; `gone` when it was deleted: the page says so instead of failing."""
    id_ = ops.Id.model_validate(args).id
    try:
        return await _memory(tool, {"id": id_})
    except ops.OpError as e:
        if e.code != "not_found":
            raise
        return {"id": id_, "gone": True}


async def _item(db: Db, args: dict) -> dict:
    """One memory with its entities; a document's piece, or a fact read in it, names the document. `replaced`: deleting
    it makes the memory it replaced current again (memory_restore)."""
    m = await _found("memory_get", args)
    if m.get("gone"):
        return m | {"document": None}
    row = await db.one("memories", columns="derived_from", id=m["id"]) or {}
    source = m.get("document_id") or row.get("derived_from")
    doc = await db.one("documents", columns="title,uri", id=source) if source else None
    replaced = bool(await db.select("memories", columns="id", superseded_by=m["id"], status="superseded"))
    return m | {"document": doc, "replaced": replaced}


async def _entity(db: Db, args: dict) -> dict:
    """One entity for its focus view (board W-31): its memories newest first, and the entities it is related to with
    the relation's predicate and their memory counts."""
    entity = await _found("entity_get", args)
    if entity.get("gone"):
        return entity
    held = {m["id"] for m in await _current(db)}
    rows = await _rows(
        db,
        "memories",
        "id",
        held & set(entity["memories"]),
        "id,content,status,writer,created_at,document_id:derived_from",
    )
    current = sorted(rows, key=lambda m: m["created_at"], reverse=True)
    stale = {
        p["memory_a"]
        for p in await db.select("contradictions", columns="memory_a", is_null=("resolved_at",), kind="stale")
    }
    hour = datetime.now(UTC) - timedelta(hours=1)
    others: dict[str, str] = {}
    gone = await _superseded(db)
    relations = [r for r in entity["relations"] if r["memory_id"] not in gone]
    for r in relations:
        other = r["object_id"] if r["subject_id"] == entity["id"] else r["subject_id"]
        if other != entity["id"]:
            others.setdefault(other, r["predicate"])
    names = {e["id"]: e for e in await _rows(db, "entities", "id", others, "id,name,type,aliases")}
    counts = Counter(
        x["entity_id"] for x in await _rows(db, "memory_entities", "entity_id", names) if x["memory_id"] in held
    )
    return {
        **{k: entity[k] for k in ("id", "name", "type", "aliases", "created_at")},
        "owner": _is_owner(entity),
        "count": len(current),
        "relations": len(relations),
        "memories": [
            m | {"stale": m["id"] in stale, "new": datetime.fromisoformat(m["created_at"]) > hour} for m in current
        ],
        "neighbors": [
            {
                "id": e,
                "name": names[e]["name"],
                "type": names[e]["type"],
                "owner": _is_owner(names[e]),
                "count": counts[e],
                "predicate": p,
            }
            for e, p in others.items()
            if e in names
        ],
    }


views.VIEWS["memory.item"] = views.ViewSpec(("memory_processing", "documents"), _item, every=30)
views.VIEWS["memory.entity"] = views.ViewSpec(("memory_processing", "documents"), _entity, every=30)


class EntityEdit(ops.Args):
    id: str
    name: str | None = Field(None, min_length=1)
    type: Literal[tuple(ENTITY_TYPES)] | None = None  # pyright: ignore[reportInvalidTypeForm]
    add_aliases: list[str] | None = None
    remove_aliases: list[str] | None = None


@ops.op("mem.entity_edit", EntityEdit)
async def mem_entity_edit(db: Db, args: EntityEdit, caller: ops.Caller) -> dict:
    await _memory("entity_edit", args.model_dump(exclude_none=True))
    return {}


class Merge(ops.Args):
    from_id: str  # merged away
    into: str  # kept


@ops.op("mem.entity_merge", Merge)
async def mem_entity_merge(db: Db, args: Merge, caller: ops.Caller) -> dict:
    await _memory("entity_merge", {"from": args.from_id, "into": args.into})
    return {}


@ops.op("mem.entity_rm", ops.Id)
async def mem_entity_rm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    """The entity, its links and relations go; its memories stay (entity_rm)."""
    await _memory("entity_rm", {"id": args.id})
    return {}


class Find(ops.Args):
    name_contains: str = Field(min_length=1)


@ops.op("mem.entities", Find, wakes=False)
async def mem_entities(db: Db, args: Find, caller: ops.Caller) -> dict:
    """Entities whose name contains the text: the choices of "Merge with…"."""
    found = (await _memory("entity_list", {"name_contains": args.name_contains}))["entities"]
    return {"entities": found[:20], "total": len(found)}


class Retry(ops.Args):
    id: str | None = None  # null: every memory and document with a problem


@ops.op("mem.retry", Retry)
async def mem_retry(db: Db, args: Retry, caller: ops.Caller) -> dict:
    ids: list[str | None] = [args.id]
    if args.id:  # a document's id stands for its pieces too
        ids += [
            m["id"]
            for m in await db.select("memories", columns="id", document_id=args.id, not_null=("extract_problem",))
        ]
    return {
        "count": sum([await db.rpc("memory_retry", p_id=i) for i in ids]) + await db.rpc("document_retry", p_id=args.id)
    }


class ClientId(ops.Args):
    client_id: str


@ops.op("client.rm", ClientId)
async def client_rm(db: Db, args: ClientId, caller: ops.Caller) -> dict:
    """Its tokens are refused at once; only a new consent grants it again (D-CL)."""
    if not await db.delete("mem_clients", client_id=args.client_id):
        raise ops.not_found("Granted client", args.client_id)
    return {}


class Rights(ops.Args):
    client_id: str
    rights: list[Literal[RIGHTS]] = Field(min_length=1)  # pyright: ignore[reportInvalidTypeForm]


@ops.op("client.rights", Rights)
async def client_rights(db: Db, args: Rights, caller: ops.Caller) -> dict:
    chosen = [r for r in RIGHTS if r in args.rights]
    if not await db.update("mem_clients", {"rights": chosen}, client_id=args.client_id):
        raise ops.not_found("Granted client", args.client_id)
    return {}


class Source(ops.Args):
    target: str = Field(min_length=1)  # a folder on Core's computer, or drive:FOLDER_ID
    account: str | None = None  # the Google account that reads a Drive folder
    name: str | None = Field(None, min_length=1, max_length=300)  # a Drive folder's name, shown for its id


class DriveFolders(ops.Args):
    account: str
    parent: str | None = Field(None, min_length=1, max_length=200)  # a folder id; null: My Drive


@ops.op("ingest.drive_folders", DriveFolders, wakes=False)
async def ingest_drive_folders(db: Db, args: DriveFolders, caller: ops.Caller) -> dict:
    """The folders directly in a Drive folder, by name."""
    if args.account not in await google.accounts(db):
        raise ops.not_found("Google account", args.account)
    parent = (args.parent or "root").replace("\\", "\\\\").replace("'", "\\'")
    params = {
        "q": f"'{parent}' in parents and mimeType = '{NATIVE}folder' and trashed = false",
        **ALL_DRIVES,
        "includeItemsFromAllDrives": "true",
        "pageSize": 1000,
        "orderBy": "name_natural",
        "fields": "nextPageToken,files(id,name)",
    }
    folders: list[dict] = []
    try:
        async with asyncio.timeout(FOLDERS_SECONDS):
            async for page in google.api_for(args.account).pages(f"{DRIVE}/files", params):
                folders += [{"id": f["id"], "name": f.get("name") or f["id"]} for f in page.get("files") or []]
    except google.GoogleError as e:
        if isinstance(e, google.NotConnected) or e.reason == "invalid_grant":
            raise ops.OpError("refused", f"The sign-in of {args.account} has expired. Connect it again.") from None
        if e.reason in google.SCOPE_REASONS:
            raise ops.OpError("refused", f"{args.account} was connected without access to Google Drive.") from None
        raise ops.OpError("failed", f"Google Drive refused the list ({e.reason}).") from None
    except (httpx.HTTPError, TimeoutError):
        raise ops.OpError("failed", "Google Drive did not answer. Try again.") from None
    return {"folders": folders}


@ops.op("ingest.add", Source)
async def ingest_add(db: Db, args: Source, caller: ops.Caller) -> dict:
    """Audited by the table's trigger (`ingest.add`); the memory process follows the table."""
    if args.target.startswith(DRIVE_TARGET):
        if not args.account:
            raise ops.OpError("invalid", "A Drive folder needs the Google account that reads it.")
        row: dict[str, Any] = {"kind": "drive", "location": args.target[len(DRIVE_TARGET) :], "account": args.account}
        if args.name:
            row["cursor"] = {"name": args.name}  # beside the page token, which every write of the cursor keeps
    else:
        if args.account:
            raise ops.OpError("invalid", "An account is only for drive:FOLDER_ID sources.")
        if not local_path(args.target):
            raise ops.OpError(
                "invalid", "A source folder is a local absolute path on Core's computer (no network share)."
            )
        path = Path(args.target).resolve()
        if not path.is_dir():
            raise ops.OpError("refused", f"{path} is not a folder on Core's computer.")
        row = {"kind": "local", "location": str(path)}
        for other in await db.select("ingest_sources", kind="local"):
            for inner, outer in ((str(path), other["location"]), (other["location"], str(path))):
                with contextlib.suppress(PathRefused):
                    inside(inner, [outer])
                    if inner != outer:  # the same folder is the unique index's message
                        raise ops.OpError(
                            "refused",
                            f"{path} overlaps source {other['id']} ({other['location']}); "
                            "every file is already read from one source.",
                        )
    try:
        made = await db.insert("ingest_sources", row)
    except APIError as e:
        if e.code == "23505":
            raise ops.OpError("refused", f"{row['location']} is already a source.") from None
        raise
    return {"id": made["id"]}


@ops.op("ingest.rm", ops.Id)
async def ingest_rm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    if not await db.rpc("ingest_source_rm", p_id=args.id):
        raise ops.not_found("Source", args.id)
    return {}


@ops.op("ingest.rescan", Retry)
async def ingest_rescan(db: Db, args: Retry, caller: ops.Caller) -> dict:
    if not (count := await db.rpc("ingest_rescan", p_id=args.id)):
        raise ops.not_found("Source", args.id) if args.id else ops.OpError("not_found", "No source is added.")
    return {"count": count}
