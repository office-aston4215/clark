"""Lightweight memory tool descriptions and argument contracts, without service/model imports."""

from typing import Literal

from clark.kernel.permissions import SENSITIVITIES

Right = Literal["read", "write", "delete", "confirm"]  # confirm: the owner and Core only (D-ER)
STATUSES = ["confirmed_fact", "owner_statement", "external_info", "inference"]
# D-GC: the closed lists of memory_content and entities (their CHECK constraints hold the same values).
CATEGORIES = {
    "profile": "facts about the owner themselves",
    "person": "facts about someone else",
    "relation": "how people, organizations or things are connected",
    "event": "dated events, appointments, deadlines",
    "work": "jobs, projects, study",
    "finance": "money, accounts, purchases, taxes",
    "health": "body, illness, medicine, fitness",
    "preference": "what the owner likes or wants",
    "place": "places and addresses",
    "device": "devices and their setup",
    "system": "Clark itself: triggers, Agents, settings",
    "rule": "a work rule: how the owner wants work done (only the owner and Core write these)",
    "document": "a piece or the description of a document",
    "uncategorized": "nobody said",
}
WRITTEN = [c for c in CATEGORIES if c not in ("document", "uncategorized")]  # what a writer picks from
SOURCE_KINDS = [
    "conversation",
    "email",
    "calendar",
    "document",
    "device",
    "notification",
    "web",
    "agent",
    "owner_ui",
    "import",
]
EXTRACTION_METHODS = ["owner_dictation", "conversation", "llm_extraction", "consolidation", "import", "agent_write"]
ENTITY_TYPES = ["person", "organization", "place", "device", "account", "project", "other"]


def _schema(required: dict, optional: dict | None = None) -> dict:
    return {
        "type": "object",
        "properties": {**required, **(optional or {})},
        "required": list(required),
        "additionalProperties": False,
    }


def _s(description: str, **extra) -> dict:
    return {"type": "string", "description": description, **extra}


DATE = "ISO 8601 date or timestamp."
STATUS = _s(
    "confirmed_fact, owner_statement, external_info or inference. Only the owner writes confirmed_fact; an "
    "owner_statement by anyone but the owner or Core is stored as inference.",
    enum=STATUSES,
)
ENTITY = {
    "type": "object",
    "properties": {"type": _s("Entity type.", enum=ENTITY_TYPES), "name": _s("Entity name or alias.")},
    "required": ["type", "name"],
    "additionalProperties": False,
}
NAMES = {"type": "array", "items": {"type": "string"}}
NO_OWNER_MESSAGE = "Not confirmed: the owner said nothing in this turn."
CONFIRM_ID = {"id": _s("Id of the memory the owner just said is right.")}
CORE_CONFIRM_SCHEMA = _schema(CONFIRM_ID)  # what Core's model sees: its handler adds the evidence, never the model

# name -> (description, JSON schema of the arguments, the right it needs)
TOOLS: dict[str, tuple[str, dict, Right]] = {
    "memory_search": (
        (
            "Search memories and document chunks (full text, trigram, vector, entity graph; reranked). Returns the "
            "rows best first."
        ),
        _schema(
            {"query": _s("What to look for.")},
            {
                "limit": {"type": "integer", "minimum": 1, "description": "Rows to return. Default 10."},
                "after": _s("Only memories on or after this time. " + DATE),
                "before": _s("Only memories on or before this time. " + DATE),
                "include_superseded": {"type": "boolean", "description": "Include superseded memories. Default false."},
                "statuses": {
                    "type": "array",
                    "items": {"enum": STATUSES},
                    "description": "Only memories with one of these epistemic statuses.",
                },
                "writers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only memories by these "
                    "writers: an entry ending in a colon is a prefix (agent:), else exact (owner).",
                },
                "categories": {
                    "type": "array",
                    "items": {"enum": list(CATEGORIES)},
                    "description": 'Only memories of these categories. Work rules: ["rule"].',
                },
                "source_kinds": {
                    "type": "array",
                    "items": {"enum": SOURCE_KINDS},
                    "description": "Only memories "
                    "that came from these kinds of source (one with no known source never matches).",
                },
                "documents": {
                    "enum": ["include", "exclude", "only"],
                    "description": "Document chunks: include (default), exclude or only.",
                },
                "hops": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "How many relations away from the query's "
                    "entities the graph leg looks. Default 2; 0 turns the graph leg off.",
                },
                "min_score": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "description": "Only rows whose rerank "
                    "score (0 to 1) is at least this; only the top 20 fused rows are reranked, so "
                    "at most those can return.",
                },
                "mode": {"enum": ["all", "any"], "description": "Full text: every word (default) or any word."},
            },
        ),
        "read",
    ),
    "memory_get": (
        "One memory by id, with its entities, the relations it asserts and its open marks (conflicts, duplicates, stale items).",
        _schema({"id": _s("Memory id.")}),
        "read",
    ),
    "memory_conflicts": (
        (
            "Open review items, oldest first, each with kind and reason: conflict and duplicate pairs of memories that "
            "disagree or repeat each other, and stale items (b is null): a memory whose source document changed or was "
            "removed."
        ),
        _schema({}),
        "read",
    ),
    "entity_get": (
        (
            "One entity by id, or by exact name or alias among the entities not merged away (a name several share is "
            "refused with their ids), with its relations and the ids of its memories."
        ),
        _schema({}, {"id": _s("Entity id."), "name": _s("Entity name or alias.")}),
        "read",
    ),
    "entity_list": (
        "Entities (not merged away), by name.",
        _schema({}, {"name_contains": _s("Only entities whose name contains this text (case-insensitive).")}),
        "read",
    ),
    "document_get": (
        "A document with its description, and its chunks in order.",
        _schema({"id": _s("Document id.")}),
        "read",
    ),
    "memory_write": (
        "Write one memory. An exact duplicate of an active memory returns the old id.",
        _schema(
            {
                "content": _s("The memory, self-contained."),
                "epistemic_status": STATUS,
                "category": _s(
                    "What it is about: " + "; ".join(f"{c}: {CATEGORIES[c]}" for c in WRITTEN) + ".", enum=WRITTEN
                ),
            },
            {
                "sensitivity": _s(
                    "Who may see it. normal; personal; sensitive (health, finance, legal, intimate "
                    "relations); secret_ref: it only says where a secret is kept, never the secret "
                    "itself. Default: sensitive for health and finance, else normal.",
                    enum=list(SENSITIVITIES),
                ),
                "occurred_at": _s("When it happened. " + DATE),
                "valid_from": _s("Start of the time it holds. " + DATE),
                "valid_to": _s("End of the time it holds. " + DATE),
                "source_uri": _s("Where it came from."),
                "supersedes": _s("Id of the memory this one replaces; it must not already be superseded."),
                "quotes_owner": {
                    "type": "boolean",
                    "description": "True when this quotes the owner: a "
                    "confirmed_fact is then stored as owner_statement (by Core) or inference (by others).",
                },
            },
        ),
        "write",
    ),
    "document_write": (
        "Write a document; it is stored as overlapping chunks, each searchable as an external_info memory. Writing a uri you wrote before replaces that earlier document and its chunks.",
        _schema({"title": _s("Title."), "text": _s("The whole text.")}, {"uri": _s("Where it came from.")}),
        "write",
    ),
    "memory_delete": (
        "Delete a memory, or a document with all its chunks. A memory it superseded becomes current again.",
        _schema({"id": _s("Memory or document id.")}),
        "delete",
    ),
    "memory_resolve": (
        (
            "Settle an open item. A conflict or duplicate pair: keep one of its two memories and supersede the other. A "
            "stale item: keep its memory once checked against the source (nothing is superseded), or delete the memory "
            "with memory_delete. Ids come from memory_conflicts, memory_get or the memory bundle."
        ),
        _schema(
            {"contradiction_id": _s("Pair id."), "keep": _s("Id of the memory to keep: one side of the pair.")},
            {"note": _s("Why; stored on the pair.")},
        ),
        "write",
    ),
    "entity_merge": (
        "Merge one entity into another: relations and memory links move, names become aliases.",
        _schema({"from": _s("Entity id merged away."), "into": _s("Entity id kept.")}),
        "write",
    ),
    "relation_add": (
        (
            "Add a relation: subject predicate object. Each entity is found by type and name or alias (case-insensitive, "
            "not merged away), or created. Without memory_id it also writes the short memory 'subject predicate "
            "object' as yours (owner_statement for the owner, inference otherwise); with memory_id the relation joins "
            "that memory, whose extraction must have finished. An identical relation is not added again: its id comes "
            "back with added false."
        ),
        _schema(
            {
                "subject": ENTITY,
                "predicate": _s("lower_snake_case English, e.g. works_at.", pattern="^[a-z][a-z0-9_]{0,63}$"),
                "object": ENTITY,
            },
            {
                "memory_id": _s("Memory the relation belongs to."),
                "valid_from": _s("Start of the time it holds. " + DATE),
                "valid_to": _s("End of the time it holds. " + DATE),
            },
        ),
        "write",
    ),
    "relation_rm": (
        "Delete one relation by id (from memory_get or entity_get); its memory stays.",
        _schema({"id": _s("Relation id.")}),
        "delete",
    ),
    "entity_edit": (
        (
            "Rename an entity, change its type, or add or remove aliases. A rename keeps the old name as an alias. A name "
            "or alias that another entity of the same type already has is refused: merge them with entity_merge "
            "instead."
        ),
        {
            **_schema(
                {"id": _s("Entity id.")},
                {
                    "name": _s("New name."),
                    "type": _s("New type.", enum=ENTITY_TYPES),
                    "add_aliases": {**NAMES, "description": "Aliases to add."},
                    "remove_aliases": {**NAMES, "description": "Aliases to remove (case-insensitive)."},
                },
            ),
            "minProperties": 2,
        },
        "write",
    ),
    "entity_rm": (
        (
            "Delete an entity with its memory links and relations; entities merged into it go too. Its memories stay, "
            "so a later memory that names it can bring it back through extraction."
        ),
        _schema({"id": _s("Entity id.")}),
        "delete",
    ),
    "memory_confirm": (
        (
            "Mark a memory as a confirmed fact because the owner just said it is right. Only on the owner's own words in "
            "this conversation: the owner's newest message is recorded as the evidence, and without one it is refused."
        ),
        _schema(CONFIRM_ID, {"message_id": _s("The owner's message that confirms it.")}),
        "confirm",
    ),
}

_WRITE = TOOLS["memory_write"][1]
# memory_write for the owner's app and external clients, some of which do not know categories: it may be left out
# (uncategorized)
OPEN_WRITE_SCHEMA = {
    **_WRITE,
    "required": [r for r in _WRITE["required"] if r != "category"],
    "properties": {
        **_WRITE["properties"],
        "category": {
            **_WRITE["properties"]["category"],
            "enum": [*WRITTEN, "uncategorized"],
            "default": "uncategorized",
        },
    },
}
