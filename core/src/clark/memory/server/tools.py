"""The memory tools, once: `call(db, caller, name, args)` for the MCP server and the loopback port.

Search embeds the query and reranks the top RERANK_CANDIDATES fused rows with the process's models (`MODELS`, D-CI).
A refusal raises Refused with its text; the server gives that text back to the caller."""

import logging
import re
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from postgrest.exceptions import APIError

from clark.documents.chunking import chunk
from clark.kernel.db import PAGE_ROWS
from clark.memory.models import MODELS
from clark.memory.server.contracts import NO_OWNER_MESSAGE, OPEN_WRITE_SCHEMA, TOOLS

log = logging.getLogger("clark.memory.server")

RERANK_CANDIDATES = 20  # D-CI: the reranker reorders this many fused rows
INTERNAL = "internal error in memory (the detail is in its log)"

MEMORY_COLUMNS = (
    "id, content, epistemic_status, occurred_at, valid_from, valid_to, status, superseded_by, writer, "
    "source, document_id, seq, extracted_at, extract_problem, created_at, category, sensitivity, source_kind, "
    "source_ref, extraction_method"
)
ENTITY_COLUMNS = "id, name, type, aliases, merged_into, created_at"
ID_CHUNK = 100  # ids per `in.(...)` filter: about 3.7 KB of URL
RECENT_RESOURCE_ROWS = 50  # a page size: memory://recent says "the newest 50; use memory_search for more"


class Refused(Exception):
    """A call the caller may not make or got wrong; the text is the answer."""


class NotFound(Refused):
    """A named thing that does not exist."""


@dataclass(frozen=True)
class Caller:
    writer: str  # owner, agent:<slug> or client:<client_id>
    rights: frozenset[str]  # what it may do: a client's row says; the owner and Core also confirm (D-DK, D-ER)
    sees: tuple[str, ...] | None = None  # the sensitivities of the memories it may see; None: all of them (D-GC)
    task: str | None = None  # the task an Agent writes in


# Every caller's arguments are checked here (MCP, loopback): the low-level MCP server validates nothing itself.
VALIDATORS = {name: Draft202012Validator(schema) for name, (_, schema, _) in TOOLS.items()}
# an Agent must give a category; the app and clients may not know them
OPEN_WRITE = Draft202012Validator(OPEN_WRITE_SCHEMA)


async def call(db, caller: Caller, name: str, args: dict) -> dict:
    if name not in TOOLS:
        raise Refused(f"unknown tool {name}")
    if (right := TOOLS[name][2]) not in caller.rights:
        raise Refused(f"memory {right} is not granted to {caller.writer}")
    validator = OPEN_WRITE if name == "memory_write" and not caller.writer.startswith("agent:") else VALIDATORS[name]
    if error := best_match(validator.iter_errors(args)):
        where = "/".join(str(p) for p in error.absolute_path)
        raise Refused(f"invalid arguments for {name}: {where + ': ' if where else ''}{error.message}")
    try:
        await _guard(db, caller, name, args)
        handler = HANDLERS[name]
        return await (handler(db, caller, args) if name in BY_CALLER else handler(db, args))
    except Refused:
        raise
    except APIError as e:
        if (e.code or "")[:2] in ("P0", "22", "23"):  # raised by the function, bad input, a broken constraint
            raise Refused(e.message or str(e)) from None
        log_internal(name, e)
    except Exception as e:  # noqa: BLE001 - the caller gets a fixed text, the log the place
        log_internal(name, e)
    raise Refused(INTERNAL)


def log_internal(name: str, e: Exception) -> None:
    """The error's type, code and stack, never its message: that may quote a memory body, a path or a key."""
    stack = "".join(traceback.format_tb(e.__traceback__))
    log.error("tool %s failed: %s %s\n%s", name, type(e).__name__, getattr(e, "code", "") or "", stack)


async def _hidden(db, caller: Caller, ids) -> set[str]:
    """Those of `ids` that name a memory too sensitive for the caller."""
    if caller.sees is None:
        return set()
    rows = await _by_id(db, "memories", "id, sensitivity", [i for i in ids if i])
    return {id_ for id_, row in rows.items() if row["sensitivity"] not in caller.sees}


async def _seen(db, caller: Caller, entities: list[dict]) -> list[dict]:
    """Those of `entities` the caller may see: one is seen when a memory the caller may see names it, by a link or a
    relation. One no memory names is not seen either: what named it may have been hidden."""
    if caller.sees is None:
        return entities
    ids = [e["id"] for e in entities]
    seen: set[str] = set()
    for table, column in (("memory_entities", "entity_id"), ("relations", "subject_id"), ("relations", "object_id")):
        for i in range(0, len(ids), ID_CHUNK):
            rows = await db.select(
                table,
                columns=f"{column}, memory_content!inner(sensitivity)",
                in_={column: ids[i : i + ID_CHUNK], "memory_content.sensitivity": list(caller.sees)},
            )
            seen |= {row[column] for row in rows}
    return [e for e in entities if e["id"] in seen]


async def _guard(db, caller: Caller, name: str, args: dict) -> None:
    """A memory or an entity the caller may not see does not exist for it: the tools that take one refuse its id as an
    unknown one."""
    if caller.sees is None:
        return
    if name in ("entity_edit", "entity_rm", "entity_merge"):
        for id_ in (args[k] for k in ("id", "from", "into") if k in args):
            _one(await _seen(db, caller, await db.select("entities", columns="id", id=id_)), "entity", id_)
    named = {
        "memory_get": "id",
        "memory_delete": "id",
        "memory_confirm": "id",
        "memory_write": "supersedes",
        "relation_add": "memory_id",
    }.get(name)
    ids = [args.get(named)] if named else []
    if name == "memory_resolve":
        ids = [
            m
            for p in await db.select("contradictions", id=args["contradiction_id"])
            for m in (p["memory_a"], p["memory_b"])
        ]
    elif name == "relation_rm":
        ids = [r["memory_id"] for r in await db.select("relations", columns="memory_id", id=args["id"])]
    if hidden := await _hidden(db, caller, ids):
        what, id_ = {
            "memory_resolve": ("pair", args.get("contradiction_id")),
            "relation_rm": ("relation", args.get("id")),
        }.get(name, ("memory", next(iter(hidden))))
        raise NotFound(f"{what} {id_} not found")


async def _search(db, caller: Caller, args: dict) -> dict:
    limit = args.get("limit", 10)
    if args.get("documents") == "only" and (args.get("after") or args.get("before")):
        raise Refused("after and before apply to memories, not document chunks; drop them or use documents: include.")
    embedding = await MODELS.query(db, args["query"])
    given = {
        k: args[k]
        for k in ("statuses", "writers", "categories", "source_kinds", "documents", "hops", "mode")
        if k in args
    }
    if caller.sees is not None:
        given["sensitivities"] = caller.sees
    rows = await db.rpc_rows(
        "memory_search",
        p={  # paged: a limit over max_rows gets every row
            "query_text": args["query"],
            "query_embedding": embedding,
            "limit": max(limit, RERANK_CANDIDATES),
            "after": args.get("after"),
            "before": args.get("before"),
            "include_superseded": args.get("include_superseded", False),
            **given,
        },
    )
    top, rest = rows[:RERANK_CANDIDATES], rows[RERANK_CANDIDATES:]
    if top:
        scores = await MODELS.rerank(db, args["query"], [r["content"] for r in top])
        for row, score in zip(top, scores, strict=True):
            row["rerank_score"] = score
        top.sort(key=lambda r: r["rerank_score"], reverse=True)
    found = top + rest
    if "min_score" in args:  # rows the reranker did not score cannot reach the minimum
        found = [r for r in top if r["rerank_score"] >= args["min_score"]]
    return {"results": found[:limit]}


def _one(rows: list[dict], what: str, id_: str) -> dict:
    if not rows:
        raise NotFound(f"{what} {id_} not found")
    return rows[0]


async def _by_id(db, table: str, columns: str, ids) -> dict[str, dict]:
    """Rows by id, any number: the ids go in chunks of ID_CHUNK, each one GET whose URL stays far below the 8 KB
    request-line limit of the servers in front of PostgREST (a UUID takes about 37 characters in `in.(...)`)."""
    ids = sorted(set(ids))
    rows = []
    for i in range(0, len(ids), ID_CHUNK):
        rows += await db.select(table, columns=columns, in_={"id": ids[i : i + ID_CHUNK]})
    return {row["id"]: row for row in rows}


def _other(mark: dict, id_: str) -> str:
    return mark["memory_b"] if mark["memory_a"] == id_ else mark["memory_a"]


async def _memory_get(db, caller: Caller, args: dict) -> dict:
    memory = _one(await db.select("memories", columns=MEMORY_COLUMNS, id=args["id"]), "memory", args["id"])
    id_ = memory["id"]
    links = await db.select("memory_entities", memory_id=id_)
    relations = await db.select("relations", memory_id=id_)
    entities = await _by_id(
        db,
        "entities",
        ENTITY_COLUMNS,
        [link["entity_id"] for link in links] + [r[c] for r in relations for c in ("subject_id", "object_id")],
    )
    marks = [
        m
        for column in ("memory_a", "memory_b")
        for m in await db.select("contradictions", is_null=("resolved_at",), **{column: id_})
    ]
    # a mark whose other side is hidden is left out whole: its reason may quote that side
    hidden = await _hidden(db, caller, [_other(m, id_) for m in marks])
    marks = [m for m in marks if _other(m, id_) not in hidden]
    # a stale mark has no other side
    others = await _by_id(
        db, "memories", "id, content, status, epistemic_status", [o for m in marks if (o := _other(m, id_))]
    )
    name = lambda entity_id: entities.get(entity_id, {}).get("name")
    return {
        **memory,
        "entities": [entities[link["entity_id"]] for link in links if link["entity_id"] in entities],
        "relations": [{**r, "subject": name(r["subject_id"]), "object": name(r["object_id"])} for r in relations],
        "marks": [
            {
                "id": m["id"],
                "kind": m["kind"],
                "reason": m["reason"],
                "created_at": m["created_at"],
                "other": others.get(_other(m, id_)),
            }
            for m in marks
        ],
    }


async def _memory_conflicts(db, caller: Caller, args: dict) -> dict:
    # Every open conflict, paged by Db.select (ordered by the unique id so no page repeats or skips a row), then
    # oldest first.
    rows = await db.select("contradictions", order="id", is_null=("resolved_at",))
    hidden = await _hidden(db, caller, [m[k] for m in rows for k in ("memory_a", "memory_b")])
    rows = [m for m in rows if not hidden & {m["memory_a"], m["memory_b"]}]
    rows.sort(key=lambda m: (m["created_at"], m["id"]))
    # stale: no memory_b
    memories = await _by_id(
        db,
        "memories",
        "id, content, status, epistemic_status",
        [m[k] for m in rows for k in ("memory_a", "memory_b") if m[k]],
    )
    return {
        "conflicts": [
            {
                "id": m["id"],
                "kind": m["kind"],
                "reason": m["reason"],
                "created_at": m["created_at"],
                "a": memories.get(m["memory_a"]),
                "b": memories.get(m["memory_b"]),
            }
            for m in rows
        ]
    }


async def _entity_get(db, caller: Caller, args: dict) -> dict:
    if args.get("id"):
        rows = await _seen(db, caller, await db.select("entities", columns=ENTITY_COLUMNS, id=args["id"]))
    elif args.get("name"):
        # Only entities not merged away (a merged one keeps its name, its links moved); the alias as a quoted array
        # literal: a comma, brace or quote in it stays part of the one element.
        alias = '{"' + args["name"].replace("\\", "\\\\").replace('"', '\\"') + '"}'
        named = await db.select("entities", columns=ENTITY_COLUMNS, is_null=("merged_into",), name=args["name"])
        rows = await _seen(db, caller, named)
        if not rows:
            query = db.client.table("entities").select(ENTITY_COLUMNS).is_("merged_into", None)
            rows = await _seen(db, caller, (await query.filter("aliases", "cs", alias).execute()).data)
        if len(rows) > 1:
            ids = ", ".join(sorted(f"{r['id']} ({r['type']})" for r in rows))
            raise Refused(f"{len(rows)} entities are named {args['name']}: {ids}; give its id")
    else:
        raise Refused("entity_get needs id or name")
    entity = _one(rows, "entity", args.get("id") or args["name"])
    relations = [
        r for column in ("subject_id", "object_id") for r in await db.select("relations", **{column: entity["id"]})
    ]
    links = await db.select("memory_entities", entity_id=entity["id"])
    hidden = await _hidden(db, caller, [x["memory_id"] for x in (*relations, *links)])
    return {
        **entity,
        "relations": [r for r in relations if r["memory_id"] not in hidden],
        "memories": [link["memory_id"] for link in links if link["memory_id"] not in hidden],
    }


async def _entity_list(db, caller: Caller, args: dict) -> dict:
    text = args.get("name_contains")
    rows: list[dict] = []
    while True:  # paged past the server's max_rows, a fresh query per page (as Db.select)
        q = db.client.table("entities").select(ENTITY_COLUMNS).is_("merged_into", None)
        if text:  # % and _ taken literally; PostgREST reads * as a wildcard, so the rows are checked again below
            q = q.ilike("name", "%" + re.sub(r"([%_\\])", r"\\\1", text) + "%")
        page = (await q.order("name").order("id").range(len(rows), len(rows) + PAGE_ROWS - 1).execute()).data
        rows += page
        if len(page) < PAGE_ROWS:
            break
    rows = [e for e in rows if not text or text.casefold() in e["name"].casefold()]
    return {"entities": await _seen(db, caller, rows)}


async def _document_get(db, caller: Caller, args: dict) -> dict:
    document = _one(
        await db.select("documents", columns="id, title, uri, writer, description, created_at", id=args["id"]),
        "document",
        args["id"],
    )
    chunks = await db.select("memories", columns=MEMORY_COLUMNS, order="seq", document_id=args["id"])  # paged
    return {**document, "chunks": [c for c in chunks if caller.sees is None or c["sensitivity"] in caller.sees]}


def _status(caller: Caller, args: dict) -> str:
    """The schema requires it of every caller; only the owner writes confirmed_fact, and only the owner and Core
    owner_statement. `quotes_owner` is the caller's own word: Core's gives owner_statement, anyone else's inference."""
    status = args["epistemic_status"]
    if caller.writer == "owner":
        return status
    if status == "confirmed_fact":
        if not args.get("quotes_owner"):
            raise Refused(
                "Only the owner writes confirmed_fact. Write owner_statement with quotes_owner when you quote "
                "the owner; otherwise external_info or inference."
            )
        status = "owner_statement"
    if status == "owner_statement" and "confirm" not in caller.rights:  # the right only the owner and Core have (D-ER)
        return "inference"
    return status


EVENT_SOURCES = {  # a trigger's kind -> the source kind and the payload's key of the item's own id
    "gmail": ("email", "message_id"),
    "calendar": ("calendar", "event_id"),
    "notification": ("notification", "key"),
    "file_watch": ("document", "file"),
    "device": ("device", None),
    "health": ("device", None),
    "webhook": ("web", None),
}


async def _origin(db, caller: Caller) -> dict:
    """Where what the caller writes came from (D-GC), read from who it is and the task it is in, never from the model:
    an owner's message, another Agent's, or the event that opened the task; else the task itself (a subtask, a
    schedule)."""
    if caller.writer == "owner":
        return {"source_kind": "owner_ui", "extraction_method": "owner_dictation"}
    kind, ref, method = "agent", caller.task, "agent_write"  # an external client is an Agent of another program
    tasks = await db.select("tasks", columns="origin_message_id,origin_event_id", id=caller.task) if caller.task else []
    message = tasks[0]["origin_message_id"] if tasks else None
    event = tasks[0]["origin_event_id"] if tasks else None
    if message:
        ref = message
        if [m for m in await db.select("messages", columns="from_agent", id=message) if m["from_agent"] is None]:
            kind = method = "conversation"
    elif event:
        for e in await db.select("events", columns="dedup_key,payload", id=event):
            # the dedup key starts with the trigger's kind (kernel.events.emit); `source` may be another name
            if found := EVENT_SOURCES.get(e["dedup_key"].split(":", 1)[0]):
                payload = e["payload"]
                if payload.get("folder") and payload.get("path"):  # file_watch: the path is under its folder
                    payload = {"file": str(Path(payload["folder"]) / payload["path"])}
                kind, ref = found[0], str(payload.get(found[1]) or event)
    return {"source_kind": kind, "source_ref": ref, "extraction_method": method}


async def _memory_write(db, caller: Caller, args: dict) -> dict:
    p = {
        "content": args["content"],
        "epistemic_status": _status(caller, args),
        "writer": caller.writer,
        "origin": await _origin(db, caller),
        **{
            k: args[k]
            for k in ("category", "sensitivity", "occurred_at", "valid_from", "valid_to", "supersedes")
            if args.get(k)
        },
    }
    if args.get("source_uri"):
        p["source"] = {"uri": args["source_uri"]}
    return await db.rpc("memory_write", p=p)


async def _document_write(db, caller: Caller, args: dict) -> dict:
    document = {
        "title": args["title"],
        "uri": args.get("uri"),
        "chunks": [{"seq": i, "content": c} for i, c in enumerate(chunk(args["text"]))],
    }
    return await db.rpc(
        "memory_write", p={"writer": caller.writer, "epistemic_status": "external_info", "document": document}
    )


async def _memory_delete(db, args: dict) -> dict:
    return {"deleted": await db.rpc("memory_delete", p_id=args["id"])}


async def _memory_resolve(db, caller: Caller, args: dict) -> dict:
    return await db.rpc(
        "memory_resolve",
        p_id=args["contradiction_id"],
        p_keep=args["keep"],
        p_note=args.get("note"),
        p_writer=caller.writer,
    )


async def _entity_merge(db, args: dict) -> dict:
    await db.rpc("entity_merge", p_from=args["from"], p_into=args["into"])
    return {"merged": args["from"], "into": args["into"]}


async def _now() -> None:
    """No wait: a tool's name vectors are made at once, as a search's query vector."""


async def _relation_add(db, caller: Caller, args: dict) -> dict:
    """Both names' vectors go along; the SQL stores one only on an entity it creates (the extractor matches names by
    vector). The relation's memory is the caller's, with the status `_status` gives a statement by them. The SQL refuses
    a limited caller an end or a relation that only hidden memories hold."""
    vectors = await MODELS.passages(db, [args["subject"]["name"], args["object"]["name"]], _now)
    sides = {side: {**args[side], "embedding": v} for side, v in zip(("subject", "object"), vectors, strict=True)}
    status = "owner_statement" if caller.writer == "owner" else "inference"
    sees = {} if caller.sees is None else {"sensitivities": caller.sees}
    return await db.rpc(
        "memory_relation_add",
        p={
            **args,
            **sides,
            **sees,
            "writer": caller.writer,
            "epistemic_status": status,
            "origin": await _origin(db, caller),
        },
    )


async def _relation_rm(db, args: dict) -> dict:
    return {"deleted": await db.rpc("memory_relation_rm", p_id=args["id"])}


async def _entity_edit(db, caller: Caller, args: dict) -> dict:
    p = dict(args)
    if args.get("name"):  # the new name's vector; the SQL keeps the old one when the name did not change
        p["embedding"] = (await MODELS.passages(db, [args["name"]], _now))[0]
    try:
        return await db.rpc("entity_edit", p=p)
    except APIError as e:  # a clash names the other entity: not to a caller that may not see it
        clash = re.match(r"entity (\S+) \(.*\) already has", e.message or "", re.DOTALL)
        if clash and not await _seen(db, caller, [{"id": clash[1]}]):
            raise Refused("another entity already has one of these names") from None
        raise


async def _entity_rm(db, args: dict) -> dict:
    """The entities merged into it go in the same DELETE, so all go or none does: deleted alone, it would set their
    `merged_into` null and bring them back. The `entity.rm` trigger audits each row."""
    try:
        id_ = str(UUID(args["id"]))  # it goes into a filter expression: nothing but an id
    except ValueError:
        raise Refused(f"entity id {args['id']!r} is not a UUID") from None
    gone = await db.client.table("entities").delete().or_(f"id.eq.{id_},merged_into.eq.{id_}").execute()
    return {"deleted": any(row["id"] == id_ for row in gone.data)}


async def _memory_confirm(db, caller: Caller, args: dict) -> dict:
    """Core's handler always sends the owner's message; only the owner's own Confirm (the Memory page) has none
    (D-ER)."""
    if caller.writer != "owner" and not args.get("message_id"):
        raise Refused(NO_OWNER_MESSAGE)
    return await db.rpc("memory_confirm", p_id=args["id"], p_message_id=args.get("message_id"))


# the handlers that write as the caller, or show only what it may see
BY_CALLER = {
    "memory_confirm",
    "memory_write",
    "document_write",
    "memory_resolve",
    "relation_add",
    "memory_search",
    "memory_get",
    "memory_conflicts",
    "entity_get",
    "entity_list",
    "entity_edit",
    "document_get",
}
HANDLERS: dict[str, Callable[..., Awaitable[dict]]] = {
    "memory_search": _search,
    "memory_get": _memory_get,
    "entity_get": _entity_get,
    "entity_list": _entity_list,
    "document_get": _document_get,
    "memory_write": _memory_write,
    "document_write": _document_write,
    "memory_delete": _memory_delete,
    "memory_resolve": _memory_resolve,
    "entity_merge": _entity_merge,
    "memory_conflicts": _memory_conflicts,
    "relation_add": _relation_add,
    "relation_rm": _relation_rm,
    "entity_edit": _entity_edit,
    "entity_rm": _entity_rm,
    "memory_confirm": _memory_confirm,
}


RESOURCE_TEMPLATES = {"memory://entity/{id}": "entity_get", "memory://document/{id}": "document_get"}
PROMPTS = {
    "recall": (
        "topic",
        (
            "Search memory for {} with memory_search, read the best rows, and summarize what is known "
            "with dates and statuses; say what is uncertain."
        ),
    ),
    "remember": (
        "text",
        (
            "Write this with memory_write, choosing a category and epistemic_status: external_info for outside sources, "
            "inference for your own conclusions and for what the owner told you.\n\n{}"
        ),
    ),
}


def need_read(caller: Caller) -> None:
    if "read" not in caller.rights:
        raise Refused(f"memory read is not granted to {caller.writer}")


async def read_resource(db, caller: Caller, uri: str) -> dict:
    """The JSON a memory:// resource holds; reading needs `read`. Entity and document go through the tools."""
    need_read(caller)
    if uri == "memory://recent":
        query = db.client.table("memories").select(MEMORY_COLUMNS).eq("status", "active").is_("document_id", None)
        if caller.sees is not None:
            query = query.in_("sensitivity", caller.sees)
        rows = (await query.order("created_at", desc=True).order("id").limit(RECENT_RESOURCE_ROWS).execute()).data
        return {"note": f"the newest {RECENT_RESOURCE_ROWS}; use memory_search for more", "memories": rows}
    for template, tool in RESOURCE_TEMPLATES.items():
        prefix = template.removesuffix("{id}")
        if uri.startswith(prefix) and len(uri) > len(prefix):
            return await call(db, caller, tool, {"id": uri.removeprefix(prefix)})
    raise NotFound(f"unknown resource {uri}")


def prompt_text(caller: Caller, name: str, args: dict | None) -> str:
    need_read(caller)
    if name not in PROMPTS:
        raise NotFound(f"unknown prompt {name}")
    argument, template = PROMPTS[name]
    value = (args or {}).get(argument)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"prompt {name} needs the argument {argument}")
    return template.format(value)
