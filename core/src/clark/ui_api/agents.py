"""The Agents page, and the grows-only tabs (sessions, transcripts, approval history,
usage) read a page at a time."""

import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from zlib import crc32

import httpx
import keyring
from pydantic import Field, model_validator

from clark.agent.mcp_client import shown
from clark.agent.tools import built_in, unknown_approvals
from clark.common.config import KEYRING_SERVICE
from clark.kernel import agents, google, permissions, tasks
from clark.kernel.db import Db
from clark.kernel.keys import KeyStore, has_value, parse_pair
from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.kernel.rows import TaskRow
from clark.kernel.status import stalled
from clark.trigger import store
from clark.ui_api import home, ops, views, work
from clark.ui_api.catalog import free_at, limit_ends

_OPEN = ["open", "running", "waiting"]
ops.REFUSALS += [agents.AgentsError, store.TriggerError, tasks.TaskError]


def description(a: dict) -> str:
    """What an Agent is for, as its card's second line: its prompt's first line (Agents have no description column)."""
    return next((line.strip() for line in (a["system_prompt"] or "").splitlines() if line.strip()), "")


def state(enabled: bool, open_states: list[str], approvals: int, model: bool = True, until: str | None = None) -> str:
    """One word for what an Agent is doing: off, needs_you (an approval waits), no_model, limited (every key of its
    model is, `until` then), running, waiting, queued, or idle."""
    if not enabled:
        return "off"
    if approvals:
        return "needs_you"
    if not model:
        return "no_model"
    if until:
        return "limited"
    return next(
        (word for s, word in (("running", "running"), ("waiting", "waiting"), ("open", "queued")) if s in open_states),
        "idle",
    )


async def _latest(db: Db, table: str, at: str, column: str, **eq) -> Any:
    """`column` of the newest matching row; None when there is none."""
    rows = await ops.newest(db, table, at, 1, columns=column, **eq)
    return rows[0][column] if rows else None


async def _activity(db: Db, agent_ids: list[str]) -> dict[str, dict]:
    """Per Agent: its open tasks, its waiting approvals (each oldest first), the line of what it does now (else did
    last), its tasks today and its last model call's time (runs are not stored)."""

    async def since_midnight() -> list[TaskRow]:
        start = work.midnight(await home.owner_zone(db)).isoformat()
        return await db.select("tasks", columns="agent_id", gt={"created_at": start}, in_={"agent_id": agent_ids})

    # ponytail: up to two queries per Agent, all at once; an owner has a handful
    open_, pending, today, titles, used = await asyncio.gather(
        db.select("tasks", order="created_at", in_={"state": _OPEN, "agent_id": agent_ids}),
        db.select("approvals", order="created_at", state="pending", in_={"agent_id": agent_ids}),
        since_midnight(),
        asyncio.gather(*(_latest(db, "tasks", "created_at", "title", agent_id=a) for a in agent_ids)),
        asyncio.gather(*(_latest(db, "usage", "at", "at", agent_id=a) for a in agent_ids)),
    )
    out = {}
    for agent_id, last, call in zip(agent_ids, titles, used, strict=True):
        mine = [t for t in open_ if t["agent_id"] == agent_id]
        asks = [p for p in pending if p["agent_id"] == agent_id]
        line = asks[-1]["summary"] if asks else mine[-1]["title"] if mine else last or ""
        out[agent_id] = {
            "open": mine,
            "approvals": asks,
            "activity": line,
            "today": sum(t["agent_id"] == agent_id for t in today),
            "last": call,
        }
    return out


async def _usable(db: Db, rows: list[dict]) -> dict[str, list[str]]:
    """Per provider of these Agents' models that takes Clark's keys: the ids of its keys that have a value."""
    providers = sorted(
        {m["provider"] for a in rows if (m := a["model"]) and m["provider"] != "local" and not m.get("base_url")}
    )
    pools = await asyncio.gather(*(KeyStore(db).usable(p) for p in providers))
    # a keyring read blocks: off the loop
    return {
        p: [k.id for k in keys if await asyncio.to_thread(has_value, k)]
        for p, keys in zip(providers, pools, strict=True)
    }


async def _standing(db: Db, rows: list[dict]) -> dict[str, dict]:
    """Per Agent: its state, what is wrong with it, until when every key of its model is limited, the ids of its stalled
    tasks, and `_activity`. A stalled task is a problem and not work, as Home counts it."""
    doing, clock, stall, limits, usable = await asyncio.gather(
        _activity(db, [a["id"] for a in rows]),
        db.rpc("db_now"),
        db.setting("tasks.stall_seconds"),
        limit_ends(db),
        _usable(db, rows),
    )
    now, out = datetime.fromisoformat(clock), {}
    for a in rows:
        problems, until, model = [], None, a["model"]
        if model:
            provider = model["provider"]
            # no key of Clark's: its limit is stored under ""
            keys = [""] if provider == "local" or model.get("base_url") else usable[provider]
            if not keys:
                problems.append("no usable key")
            until = free_at(limits, provider, model["model"], keys)
            if a["model_gone"]:
                problems.append(f"{model['model']} is no longer offered")
        try:
            permissions.validate(a["permissions"] or {})
        except permissions.PermissionsError as e:
            problems.append(f"invalid permissions: {e}")
        d = doing[a["id"]]
        silent = [t for t in d["open"] if stalled(t, now, stall)]
        problems += [f"“{t['title']}” has stalled" if t["title"] else "a task has stalled" for t in silent]
        out[a["id"]] = d | {
            "problems": problems,
            "until": until,
            "stalled": {t["id"] for t in silent},
            "state": state(
                a["enabled"],
                [t["state"] for t in d["open"] if t not in silent],
                len(d["approvals"]),
                bool(model) and not a["model_gone"],
                until,
            ),
        }
    return out


async def _list(db: Db, args: dict) -> dict:
    rows = await db.select("agents", order="slug")
    standing, groups, routes = await asyncio.gather(
        _standing(db, rows), db.select("agent_groups", order="name"), db.select("agent_routes")
    )
    group_names = {g["id"]: g["name"] for g in groups}
    slugs = {a["id"]: a["slug"] for a in rows}
    links = {(r["from_agent"], r["to_agent"]) for r in routes}
    links |= {pair for a in rows if a["parent_id"] for pair in ((a["id"], a["parent_id"]), (a["parent_id"], a["id"]))}
    out = []
    for a in rows:
        d = standing[a["id"]]
        out.append(
            {
                "slug": a["slug"],
                "name": a["name"],
                "core": a["human_channel"],
                "enabled": a["enabled"],
                "model": a["model"] and f"{a['model']['provider']}/{a['model']['model']}",
                "group": group_names.get(a["group_id"]),
                "description": description(a),
                # the routes, and the tree's own links, which need none (D-GH); one end may have gone meanwhile
                "routes_to": sorted(slugs[to] for by, to in links if by == a["id"] and to in slugs),
            }
            | {k: d[k] for k in ("problems", "state", "until", "activity", "today", "last")}
        )
    return {
        "agents": out,
        "groups": [
            {
                "name": g["name"],
                "duty": g["duty"],
                "manager": slugs.get(g["manager_agent_id"]),
                "members": [a["slug"] for a in rows if a["group_id"] == g["id"]],
            }
            for g in groups
        ],
    }


async def _agent(db: Db, args: dict) -> dict:
    a = await agents.row(db, str(args.get("slug", "")))

    async def group_() -> list[dict]:
        return await db.select("agent_groups", id=a["group_id"]) if a["group_id"] else []

    async def talk_() -> str | None:  # Clark's conversation is the newest session that is not a task's
        return (
            await _latest(db, "sessions", "started_at", "id", agent_id=a["id"], task_id=None)
            if a["human_channel"]
            else None
        )

    async def triggers_() -> tuple[list[dict], dict[str, dict]]:
        rows, zone = await asyncio.gather(
            db.select("triggers", order="created_at", agent_id=a["id"]), home.owner_zone(db)
        )
        return rows, await work.trigger_facts(db, a["id"], rows, zone)

    (
        (slugs, group, standing, events, closed),
        (newest, hooks, talk, (triggers, facts), to, from_),
    ) = await asyncio.gather(
        asyncio.gather(
            ops.agent_slugs(db),
            group_(),
            _standing(db, [a]),
            db.select("events", in_={"state": ["new", "failing"]}, agent_id=a["id"]),
            ops.newest(db, "tasks", "closed_at", CLOSED, in_={"state": work.CLOSED}, agent_id=a["id"]),
        ),
        asyncio.gather(
            ops.newest(db, "approvals", "created_at", ops.PAGE, columns="id,state", agent_id=a["id"]),
            db.setting("hooks.public_url"),
            talk_(),
            triggers_(),
            db.select("agent_routes", from_agent=a["id"]),
            db.select("agent_routes", to_agent=a["id"]),
        ),
    )
    d = standing[a["id"]]
    open_, waits = d["open"], work.asks(d["approvals"])
    unsettled = {t["origin_event_id"] for t in open_ if t["origin_event_id"]}
    events += await db.select("events", in_={"id": sorted(unsettled - {e["id"] for e in events})})
    asked = [(r["id"], r["state"]) for r in newest]
    return {
        "agent": {
            k: a[k]
            for k in (
                "slug",
                "name",
                "system_prompt",
                "model",
                "permissions",
                "workspace",
                "enabled",
                "human_channel",
                "created_by",
                "model_gone",
            )
        }
        | {"group": group[0]["name"] if group else None, "description": description(a)}
        | {k: d[k] for k in ("problems", "state", "until", "last", "activity", "today")}
        | {
            "asks": len(d["approvals"]),
            "conversation": talk,
            "approvals_seen": crc32(repr(asked).encode()),
        },  # another number: the app reads its lists again
        "routes_to": [slugs.get(r["to_agent"]) for r in to],
        "routes_from": [slugs.get(r["from_agent"]) for r in from_],
        "triggers": [
            {
                "id": t["id"],
                "kind": t["kind"],
                "spec": t["spec"],
                "enabled": t["enabled"],
                "problem": t.get("problem"),
                "line": store.describe(t, slugs),
                "by": slugs.get(t["created_by"]),
                "note": t.get("note"),
                "note_by_owner": t.get("note_by_owner"),  # whose words the note is
                "url": f"{hooks}/w/{t['id']}" if t["kind"] == "webhook" else None,
            }
            | facts[t["id"]]
            for t in triggers
        ],
        # the open tasks, then the last closed ones, newest first
        "tasks": [
            work.row(t, waits) | {"heartbeat_at": t["heartbeat_at"], "stalled": t["id"] in d["stalled"]}
            for t in open_ + closed
        ],
        "events": [
            {
                "id": e["id"],
                "source": e["source"],
                "state": e["state"],
                "attempts": e["attempts"],
                "retry_at": e["retry_at"],
                "last_error": e["last_error"],
                "created_at": e["created_at"],
            }
            for e in sorted(events, key=lambda e: e["created_at"])
        ],
    }


CLOSED = 10  # the closed tasks the agent view shows after the open ones
# limits come and end on their own
views.VIEWS["agents"] = views.ViewSpec(("agents", "tasks", "approvals", "api_keys"), _list, every=60)
# a task stalls without any row changing
views.VIEWS["agent"] = views.ViewSpec(
    ("agents", "triggers", "tasks", "events", "approvals"), _agent, every=HEARTBEAT_SECONDS
)


class Model(ops.Args):
    provider: str
    model: str
    base_url: str | None = None  # openai only, with credential: another OpenAI-compatible server
    credential: str | None = None  # the keyring entry name of that server's key (not the key)


class AgentValues(ops.Args):
    name: str | None = None
    system_prompt: str | None = None
    model: Model | None = None
    permissions: dict[str, Any] | None = None
    workspace: str | None = None
    enabled: bool | None = None
    group: str | None = None  # a group name; "" clears it


class AgentWrite(ops.Args):
    slug: str = Field(min_length=1)
    values: AgentValues


class Slug(ops.Args):
    slug: str


def _values(v: AgentValues) -> dict:
    out = {k: x for k, x in v.model_dump(exclude_unset=True).items() if x is not None or k in ("model", "workspace")}
    if v.model is not None:
        m = v.model
        try:
            parse_pair(f"{m.provider}/{m.model}")
        except ValueError as e:
            raise ops.OpError("invalid", str(e)) from None
        if (m.base_url is None) != (m.credential is None) or (m.base_url and m.provider != "openai"):
            raise ops.OpError("invalid", "base_url and credential go together, and only with provider openai.")
        out["model"] = m.model_dump(exclude_none=True)
    return out


async def _known_tools(db: Db, values: dict, *stored: dict) -> None:
    if refusal := await unknown_approvals(db, values, *stored):
        raise ops.OpError("refused", refusal)


@ops.op("agent.add", AgentWrite)
async def agent_add(db: Db, args: AgentWrite, caller: ops.Caller) -> dict:
    values = _values(args.values)
    await _known_tools(db, values)
    await agents.add(db, args.slug, values)
    return {}


@ops.op("agent.edit", AgentWrite)
async def agent_edit(db: Db, args: AgentWrite, caller: ops.Caller) -> dict:
    values = _values(args.values)
    await _known_tools(db, values, await agents.row(db, args.slug))
    await agents.edit(db, args.slug, values)
    return {}


@ops.op("agent.rm", Slug)
async def agent_rm(db: Db, args: Slug, caller: ops.Caller) -> dict:
    agent = await agents.row(db, args.slug)
    if agent["human_channel"]:
        raise ops.OpError(
            "refused", "Core cannot be removed. Removing it would erase the whole conversation with the owner."
        )
    await store.remove_agent(db, agent)  # its triggers' secrets, channels and watches too (D-AS)
    return {}


class Group(ops.Args):
    name: str = Field(min_length=1)
    duty: str | None = None
    manager: str | None = None  # an Agent slug; "" clears it
    new_name: str | None = None  # edit only


@ops.op("group.add", Group)
async def group_add(db: Db, args: Group, caller: ops.Caller) -> dict:
    row = {"name": args.name, "duty": args.duty or ""}
    if args.manager:
        row["manager_agent_id"] = (await agents.row(db, args.manager))["id"]
    await db.insert("agent_groups", row)
    return {}


@ops.op("group.edit", Group)
async def group_edit(db: Db, args: Group, caller: ops.Caller) -> dict:
    values: dict[str, Any] = {k: v for k, v in {"name": args.new_name, "duty": args.duty}.items() if v is not None}
    if args.manager is not None:
        values["manager_agent_id"] = (await agents.row(db, args.manager))["id"] if args.manager else None
    if values:
        await db.update("agent_groups", values, id=await agents.group_id(db, args.name))
    return {}


@ops.op("group.rm", ops.Name)
async def group_rm(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    await db.delete("agent_groups", id=await agents.group_id(db, args.name))  # members become ungrouped
    return {}


class Route(ops.Args):
    from_slug: str
    to_slug: str


@ops.op("route.add", Route)
async def route_add(db: Db, args: Route, caller: ops.Caller) -> dict:
    await agents.route_set(db, args.from_slug, args.to_slug)
    return {}


@ops.op("route.rm", Route)
async def route_rm(db: Db, args: Route, caller: ops.Caller) -> dict:
    await agents.route_rm(db, args.from_slug, args.to_slug)
    return {}


class TriggerAdd(ops.Args):
    agent: str
    kind: str
    spec: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None  # what to do when it fires; every event it makes carries it


class TriggerEdit(ops.Args):
    id: str
    spec: dict[str, Any]
    note: str | None = None  # absent: as it was; null or "" clears it


class Preview(ops.Args):
    spec: dict[str, Any]


class Account(ops.Args):
    account: str


class Fire(ops.Args):
    id: str
    body: str | None = None


class SealedKey(ops.Args):
    key: str  # the app's ephemeral X25519 public key, base64: the value is sealed to it


class SealedRead(SealedKey):
    id: str


@ops.op("trigger.add", TriggerAdd)
async def trigger_add(db: Db, args: TriggerAdd, caller: ops.Caller) -> dict:
    """A webhook's secret is never in the answer: the app reads it sealed with `trigger.secret`."""
    row, _ = await store.create(
        db, agent_slug=args.agent, kind=args.kind, spec=args.spec, created_by=None, note=args.note
    )
    out = {"id": row["id"]}
    if row["kind"] == "webhook":
        out["url"] = f"{await db.setting('hooks.public_url')}/w/{row['id']}"
    return out


@ops.op("trigger.edit", TriggerEdit)
async def trigger_edit(db: Db, args: TriggerEdit, caller: ops.Caller) -> dict:
    await store.edit(db, args.id, args.spec, note=args.note, keep_note="note" not in args.model_fields_set)
    return {}


@ops.op("trigger.preview", Preview, wakes=False)
async def trigger_preview(db: Db, args: Preview, caller: ops.Caller) -> dict:
    """A schedule's next three times and its time zone (the default one when the spec names none), before it is
    saved."""
    return await store.next_runs(db, args.spec, 3)


LABELS = "https://gmail.googleapis.com/gmail/v1/users/me/labels"


@ops.op("trigger.labels", Account, wakes=False)
async def trigger_labels(db: Db, args: Account, caller: ops.Caller) -> dict:
    """The labels the owner made in a connected account; Gmail's own are the same everywhere."""
    if args.account not in await google.accounts(db):
        raise ops.not_found("Google account", args.account)
    try:
        page = await google.api_for(args.account).call("GET", LABELS, retry=False)
    except (google.GoogleError, httpx.HTTPError):
        raise ops.OpError("failed", f"The labels of {args.account} could not be read.") from None
    mine = [{"id": x["id"], "name": x["name"]} for x in page.get("labels", []) if x.get("type") == "user"]
    return {"labels": sorted(mine, key=lambda x: x["name"].casefold())}


@ops.op("trigger.apps", Slug, wakes=False)
async def trigger_apps(db: Db, args: Slug, caller: ops.Caller) -> dict:
    """The apps whose notifications Clark holds now from the Agent's phones and watches, most of them first."""
    devices = permissions.allowed_devices(await agents.row(db, args.slug))
    rows = await db.select("phone_notifications", columns="device_id,key,package,app", in_={"device_id": devices})
    counts = Counter(r["package"] for r in rows)
    names = {r["package"]: r["app"] for r in rows}
    return {"apps": [{"package": p, "app": names[p] or p, "count": n} for p, n in counts.most_common()]}


@ops.op("trigger.rm", ops.Id)
async def trigger_rm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    await store.remove(db, args.id)
    return {}


@ops.op("trigger.enable", ops.Id)
async def trigger_enable(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    await store.set_enabled(db, args.id, True)
    return {}


@ops.op("trigger.disable", ops.Id)
async def trigger_disable(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    await store.set_enabled(db, args.id, False)
    return {}


@ops.op("trigger.fire", Fire)
async def trigger_fire(db: Db, args: Fire, caller: ops.Caller) -> dict:
    await store.fire(db, args.id, args.body)
    return {}


@ops.op("trigger.secret", SealedRead, wakes=False)
async def trigger_secret(db: Db, args: SealedRead, caller: ops.Caller) -> dict:
    """A sealed read (D-FA): the secret sealed to the asking app's key, audited without the value."""
    rows = await db.select("triggers", id=store.check_id(args.id))
    if not rows or rows[0]["kind"] != "webhook":
        raise ops.not_found("Webhook trigger", args.id)
    secret = await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, store.secret_name(args.id))
    if not secret:
        raise ops.not_found("Webhook secret", args.id)  # not in keyring on this computer
    sealed = ops.sealed_to(args.key, secret)
    await ops.audit(db, caller, "trigger.secret", args.id)
    return {"sealed": sealed}


class Cancel(ops.Args):
    id: str
    reason: str = Field(min_length=1)


class Note(ops.Args):
    id: str
    text: str = Field(min_length=1)


class Retry(ops.Args):
    id: str
    note: str | None = None


@ops.op("task.cancel", Cancel)
async def task_cancel(db: Db, args: Cancel, caller: ops.Caller) -> dict:
    await tasks.cancel(db, args.id, args.reason)
    return {}


@ops.op("task.note", Note)
async def task_note(db: Db, args: Note, caller: ops.Caller) -> dict:
    if not args.text.strip():
        raise ops.OpError("invalid", "The note text is empty.")
    await db.rpc("task_note", p_id=args.id, p_text=args.text)
    return {}


@ops.op("task.retry", Retry)
async def task_retry(db: Db, args: Retry, caller: ops.Caller) -> dict:
    return {"id": (await tasks.retry(db, args.id, args.note))["id"]}


@ops.op("event.retry", ops.Id)
async def event_retry(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    await db.rpc("event_retry", p_id=args.id)
    return {}


@ops.op("event.drop", ops.Id)
async def event_drop(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    await db.rpc("event_drop", p_id=args.id)
    return {}


class Tools(ops.Args):
    slug: str | None = None  # an Agent: `held` is what its permissions give it now


# an approval makes no sense for these: `permissions.validate` refuses the first three, and the last answers one
_NEVER_ASKED = {*permissions.CONTROL_TOOLS, "approval_decide"}


@ops.op("agent.tools", Tools, wakes=False)
async def agent_tools(db: Db, args: Tools, caller: ops.Caller) -> dict:
    """The tools an approval can be required for: every built-in one and the accepted ones of each MCP server, by the
    names `permissions.approval` uses."""
    row = dict(await agents.row(db, args.slug)) if args.slug else None
    try:
        held = set(built_in(row)) if row else set()
        servers = permissions.allowed_mcp(row) if row else []
    except Exception:  # noqa: BLE001 - stored permissions no tool can read: the Agent holds none, and its page says so
        held, servers = set(), []

    def first(text: str) -> str:
        return next((line.strip() for line in text.splitlines() if line.strip()), "")

    out = [
        {"name": n, "about": first(s.description), "effect": s.effect, "held": n in held, "server": None}
        for n, s in built_in().items()
        if n not in _NEVER_ASKED
    ]
    for r in await db.select("mcp_servers", order="name"):
        out += [
            # whether an MCP tool only reads is its server's word: it is shown as one that acts
            {
                "name": f"mcp.{r['name']}.{t}",
                "about": shown(first(pin["description"])),
                "effect": True,
                "held": r["name"] in servers,
                "server": r["name"],
            }
            for t, pin in sorted((r["tool_pins"] or {}).items())
        ]
    return {"tools": out}


class Page(ops.Page):
    agent: str | None = None  # a slug


async def _agent_eq(db: Db, slug: str | None) -> dict:
    """The page's filter: its Agent's id, read once per request."""
    return {"agent_id": (await agents.row(db, slug))["id"]} if slug else {}


@ops.op("sessions.page", Page, wakes=False)
async def sessions_page(db: Db, args: Page, caller: ops.Caller) -> dict:
    """A page of sessions, each with its task's title and its number of tool calls; the first page has the total."""
    eq = await _agent_eq(db, args.agent)
    rows = await ops.newest(db, "sessions", "started_at", args.limit, before=args.before, **eq)
    tasks_, calls = await asyncio.gather(
        db.select("tasks", columns="id,title", in_={"id": [r["task_id"] for r in rows if r["task_id"]]}),
        db.select("tool_calls", columns="id,session_id", in_={"session_id": [r["id"] for r in rows]}),
    )
    titles = {t["id"]: t["title"] for t in tasks_}
    out = {
        "sessions": [
            r | {"title": titles.get(r["task_id"]), "tool_calls": sum(c["session_id"] == r["id"] for c in calls)}
            for r in rows
        ]
    }
    return out if args.before else out | {"total": await ops.count(db, "sessions", **eq)}


class Transcript(ops.Args):
    session: str
    after: int = 0  # the last item id the app has
    before: int | None = None  # instead of `after`: the newest items below this id
    limit: int = Field(ops.PAGE * 4, ge=1, le=ops.PAGE_MAX)
    calls: list[str] = Field(default_factory=list)  # tool calls the app has as running: they are read again

    @model_validator(mode="after")
    def one_way(self) -> "Transcript":
        if self.before is not None and self.after:
            raise ValueError("give after or before")
        return self


@ops.op("transcript.page", Transcript, wakes=False)
async def transcript_page(db: Db, args: Transcript, caller: ops.Caller) -> dict:
    """A session's transcript items, oldest first from `after` or the newest below `before`, and the tool calls they
    started."""
    q = db.client.table("transcript_items").select("*").eq("session_id", args.session).gt("id", args.after)
    if args.before is not None:
        q = q.lt("id", args.before)
    items = cast(list[dict], (await q.order("id", desc=args.before is not None).limit(args.limit).execute()).data)
    if args.before is not None:
        items.reverse()
    started = [i["content"]["call"] for i in items if i["role"] == "tool_call" and "call" in i["content"]]
    calls = await db.select(
        "tool_calls", order="started_at", session_id=args.session, in_={"id": [*args.calls, *started]}
    )
    return {"items": items, "tool_calls": calls}


class Approvals(Page):
    state: Literal["pending", "decided", "approved", "declined"] | None = None


# what the owner said, whatever became of it
_APPROVED = [
    "approved",
    "executing",
    "executed",
    "failed",
    "outcome_unknown",
]
_OUTCOMES = {"pending": ["pending"], "approved": _APPROVED, "declined": ["denied"], "decided": [*_APPROVED, "denied"]}


@ops.op("approvals.page", Approvals, wakes=False)
async def approvals_page(db: Db, args: Approvals, caller: ops.Caller) -> dict:
    """A page of approvals, all or those of one outcome; the first page has how many there are of each."""
    eq = await _agent_eq(db, args.agent)
    rows = await ops.newest(
        db,
        "approvals",
        "created_at",
        args.limit,
        before=args.before,
        in_={"state": _OUTCOMES[args.state]} if args.state else None,
        **eq,
    )
    out: dict = {"approvals": await work.request_details(db, rows) if args.state == "pending" else rows}
    if args.before:
        return out
    kinds = ("decided", "approved", "declined")
    total, *counts = await asyncio.gather(
        ops.count(db, "approvals", **eq),
        *(ops.count(db, "approvals", in_={"state": _OUTCOMES[k]}, **eq) for k in kinds),
    )
    return out | {"total": total} | dict(zip(kinds, counts, strict=True))


class Usage(ops.Args):
    agent: str | None = None
    span: Literal[7, 30] = 30  # days


@ops.op("usage.page", Usage, wakes=False)
async def usage_page(db: Db, args: Usage, caller: ops.Caller) -> dict:
    """The last `span` days as Home counts them: tokens per model and per day, their price at list prices, the sessions
    and the heaviest tasks."""
    eq = await _agent_eq(db, args.agent)
    zone = await home.owner_zone(db)
    today = datetime.now(zone).date()
    first = today - timedelta(days=args.span - 1)
    rows = [
        r
        for r in await home.usage_rows(db, args.span, **eq)
        if datetime.fromisoformat(r["at"]).astimezone(zone).date() >= first
    ]
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"input": 0, "output": 0})
    for r in rows:
        t = totals[f"{r['provider']}/{r['model']}" if r["provider"] else "-"]
        prompt, output = home.usage_tokens(r)
        t["input"] += prompt
        t["output"] += output
    counted = home.usage_days(rows, {}, None, today, zone, args.span, await home.model_prices(db))
    return {
        "totals": [{"model": m, **t} for m, t in sorted(totals.items())],
        "days": [{"day": d["date"], "tokens": sum(d["parts"])} for d in counted["days"]],
        **{k: counted[k] for k in ("prompt_usd", "output_usd", "priced", "unpriced")},
        "sessions": len({r["session_id"] for r in rows if r["session_id"]}),
        "heaviest": await work.heaviest(db, rows),
    }
