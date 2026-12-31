"""The conversation feed with Core and the ops that act on it: chat,
reports, approvals, talk and the emergency stop. The feed is the one incremental view
(`views.ViewSpec.incremental`): items are keyed by id and sent again only when their data changed."""

import asyncio
import time
from datetime import datetime, timedelta
from uuid import UUID

from postgrest.exceptions import APIError
from pydantic import AwareDatetime, Field

from clark.kernel import voice_gate
from clark.kernel.db import Db
from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.kernel.status import core_state
from clark.protocol.contracts import About
from clark.ui_api import ops, views

PAGE = 50  # items per read: the newest page when the feed opens, then `feed.older` pages back (no cap on the whole)
TALK_SECONDS = 5  # how long op `talk` waits for what `voice` made of its request
# a body past this is cut in the feed: one runaway row once made a 230 MB frame a phone cannot hold
BODY_CHARS = 100_000


def _message(m: dict, core_id: str) -> dict:
    body = m["body"] if len(m["body"]) <= BODY_CHARS else m["body"][:BODY_CHARS] + "…"
    return {
        "kind": "message",
        "id": m["id"],
        "at": m["created_at"],
        "from": "core" if m["from_agent"] == core_id else "owner",
        "label": m["label"],
        "priority": m["priority"],
        "error": m["kind"] == "error",
        "body": body,
        "streaming": m["streaming"],
        "spoken": m["spoken"],
        "read": m["read_at"] is not None,
        "unheard": m["unheard"],
    }


async def _names(db: Db, ids) -> dict[str, str]:
    """The names of the devices with these ids."""
    wanted = sorted({i for i in ids if i})
    return (
        {d["id"]: d["name"] for d in await db.select("devices", columns="id,name", in_={"id": wanted})}
        if wanted
        else {}
    )


async def items(db: Db, before: datetime | None = None, limit: int = PAGE) -> list[dict]:
    """The newest `limit` messages between the owner and Core older than `before`, and the talks and calls since the
    oldest of them; newest first."""
    core_id = (await db.core())["id"]
    # Reads that do not need each other's answer go out together: the feed is read again on every change, and each
    # read is a round trip to the database.
    mine, theirs, calls, talks = await asyncio.gather(
        ops.newest(db, "messages", "created_at", limit, before=before, from_agent=core_id, to_agent=None),
        ops.newest(db, "messages", "created_at", limit, before=before, from_agent=None, to_agent=core_id),
        ops.newest(db, "calls", "created_at", limit, before=before),
        ops.newest(db, "conversations", "opened_at", limit, before=before),
    )
    rows = sorted(mine + theirs, key=lambda r: r["created_at"], reverse=True)[:limit]
    streaming = [r["id"] for r in rows if r["streaming"]]
    since = rows[-1]["created_at"] if len(rows) == limit else None
    spans, voice = await asyncio.gather(  # a talk or call shows even before the first message
        db.select("message_spans", order="seq", in_={"message_id": streaming}), _voice(db, since, calls, talks)
    )
    for span in spans:
        next(r for r in rows if r["id"] == span["message_id"])["body"] += span["text"]
    out = [_message(r, core_id) for r in rows] + voice
    return sorted(out, key=lambda i: i["at"], reverse=True)


async def _voice(db: Db, since: str | None, calls: list[dict], talks: list[dict]) -> list[dict]:
    """The talks and calls of the same span as the messages, as the chat shows them between messages (board
    ChatVoiceWin): a closed talk with its turns, an answered call, a missed or declined one and when it rings again."""
    calls = [c for c in calls if c["state"] in ("ended", "waiting") and (since is None or c["created_at"] > since)]
    talks = [t for t in talks if t["closed_at"] and t["call_id"] is None and (since is None or t["opened_at"] > since)]
    turns, names, spoke, ring_seconds = await asyncio.gather(  # select() sends nothing for an empty `in_`
        db.select("voice_turns", columns="conversation_id", in_={"conversation_id": [t["id"] for t in talks]}),
        _names(db, [x["device_id"] for x in [*calls, *talks]]),
        db.select("conversations", columns="call_id", in_={"call_id": [c["id"] for c in calls]}),
        db.setting("call.ring_seconds"),
    )
    connected = {r["call_id"] for r in spoke}
    return [talk_item(t, names, sum(1 for r in turns if r["conversation_id"] == t["id"])) for t in talks] + [
        call_item(c, names, ring_seconds, c["id"] in connected) for c in calls
    ]


def talk_item(t: dict, names: dict, turns: int) -> dict:
    return {
        "kind": "talk",
        "id": "talk:" + t["id"],
        "at": t["opened_at"],
        "ended_at": t["closed_at"],
        "device": names.get(t["device_id"]),
        "turns": turns,
        "failed": t["close_reason"] if t["close_reason"] in ("mic", "error") else None,
    }


def call_item(c: dict, names: dict, ring_seconds: int, dropped: bool) -> dict:
    """`outcome`: answered, declined, dropped (it was answered and its link was lost) or missed (rang out, cancelled or
    stopped); one that rings again has `next_at`. `rang_from` to `rang_until` is its last ring."""
    # the emergency stop ended a talk that ran
    ended_here = c["result"] == "answered" or c["result"] == "stopped" and dropped
    outcome = (
        "answered" if ended_here else "declined" if c["result"] == "declined" else "dropped" if dropped else "missed"
    )
    rang_from = datetime.fromisoformat(c["ring_until"]) - timedelta(seconds=ring_seconds)
    rang_until = min(datetime.fromisoformat(t) for t in (c["ring_until"], c["answered_at"], c["ended_at"]) if t)
    return {
        "kind": "call",
        "id": "call:" + c["id"],
        "at": c["created_at"],
        "outcome": outcome,
        "answered_at": c["answered_at"],
        "ended_at": c["ended_at"],
        "device": names.get(c["device_id"]),
        "next_at": c["next_at"] if c["state"] == "waiting" else None,
        "rang_from": rang_from.isoformat(),
        "rang_until": rang_until.isoformat(),
        "reason": c["reason"],
    }


async def state(db: Db) -> dict:
    slugs, core, calls, talk, system, approvals = await asyncio.gather(
        ops.agent_slugs(db),
        core_state(db),
        ops.newest(db, "calls", "created_at", 1),
        db.select("conversations", is_null=("closed_at",)),
        db.select("system_state", id=1),
        db.select("approvals", order="created_at", state="pending"),
    )
    call = calls[0] if calls and calls[0]["state"] not in ("ended", "waiting") else None
    names = await _names(db, [x["device_id"] for x in [*([call] if call else []), *talk]])
    system = system[0]
    return {
        "emergency_stop": system["emergency_stop"],
        "stop_since": system["changed_at"] if system["emergency_stop"] else None,  # the banner's "Since 14:22"
        "core": core,
        "approvals": [
            {
                "id": a["id"],
                "agent": slugs.get(a["agent_id"], a["agent_id"]),
                "tool": a["tool"],
                "summary": a["summary"],
                "at": a["created_at"],
            }
            for a in approvals
        ],
        "call": call
        and {
            "id": call["id"],
            "state": call["state"],
            "reason": call["reason"],
            "device": names.get(call["device_id"]),
        },
        "conversation": {"id": talk[0]["id"], "device": names.get(talk[0]["device_id"]), "since": talk[0]["opened_at"]}
        if talk
        else None,  # the chat's talk timer counts from it
    }


async def _read(db: Db, args: dict) -> dict:
    feed_items, feed_state = await asyncio.gather(items(db), state(db))
    return {"items": feed_items, "state": feed_state, "whole": len(feed_items) < PAGE}


# `tasks`: Core claims and closes one per answer. `tool_calls`: what it does meanwhile. `every`: a heartbeat that stops
# wakes nobody.
views.VIEWS["feed"] = views.ViewSpec(
    (
        "message_content",
        "message_delivery",
        "message_spans",
        "approvals",
        "tasks",
        "system_state",
        "calls",
        "conversations",
        "tool_calls",
    ),
    _read,
    every=HEARTBEAT_SECONDS,
    incremental=True,
)


class ChatSend(ops.Args):
    id: UUID  # the app's: sent again after a lost answer, it is still one message
    body: str = Field(min_length=1)


class Older(ops.Args):
    before: AwareDatetime
    limit: int = Field(PAGE, ge=1, le=PAGE)


class Through(ops.Args):
    through: AwareDatetime


class Decide(ops.Args):
    id: str
    approve: bool


class Stop(ops.Args):
    on: bool
    at: AwareDatetime  # the app's clock, as a device's stop carries it (`device_stop`)


class Talk(ops.Args):
    device: str | None = None  # a device id; absent: the calling device
    end: bool = False
    about: About | None = None  # an alarm or a missed call the talk is about


@ops.op("chat.send", ChatSend)
async def chat_send(db: Db, args: ChatSend, caller: ops.Caller) -> dict:
    """The message keeps the app's `id`, so the app swaps its own copy for the feed's once that arrives."""
    id, core = str(args.id), (await db.core())["id"]
    try:
        await db.insert("messages", {"id": id, "to_agent": core, "body": args.body})
    except APIError as e:
        if e.code != "23505":
            raise
        row = await db.one("messages", id=id)
        if row is None or row["from_agent"] is not None or row["to_agent"] != core:
            raise ops.OpError("refused", "This id belongs to another message.") from e
    return {"id": id}


@ops.op("chat.stop", ops.NoArgs)
async def chat_stop(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    """The composer's Stop: Core's current turn ends. The channel is a stamp, `system_state.core_stop_at`: every
    executor wakes on a system_state change and `agent_wake` returns the stamp, so Core's scheduler, in its own
    process, sees a new one in its next read (`CoreRun.owner_stop`). No turn running: nothing changes."""
    await db.update("system_state", {"core_stop_at": "now"}, id=1)
    return {}


@ops.op("feed.older", Older, wakes=False)
async def feed_older(db: Db, args: Older, caller: ops.Caller) -> dict:
    return {"items": await items(db, args.before, args.limit)}


@ops.op("reports.read", Through)
async def reports_read(db: Db, args: Through, caller: ops.Caller) -> dict:
    """The reports shown up to `through` are read; a critical one is read by the alarm, over device-link."""
    now = datetime.now(args.through.tzinfo).isoformat()
    ids = [
        row["id"]
        for row in await voice_gate.unread(db, (await db.core())["id"])
        if row["label"] != "critical" and datetime.fromisoformat(row["created_at"]) <= args.through
    ]
    for i in range(0, len(ids), 100):  # 100 ids a request keeps the URL far below the request-line limit
        await db.client.table("message_delivery").update({"read_at": now}).in_("message_id", ids[i : i + 100]).execute()
    return {}


@ops.op("approval.decide", Decide)
async def approval_decide(db: Db, args: Decide, caller: ops.Caller) -> dict:
    if caller.platform is None:
        raise ops.OpError("refused", "This device is not signed in as a device.")
    await db.rpc("approval_decide", p_id=args.id, p_approve=args.approve, p_via=caller.platform)
    return {}


@ops.op("estop.set", Stop)
async def estop_set(db: Db, args: Stop, caller: ops.Caller) -> dict:
    """The same function a device's stop calls: setting always applies; a clear older than the last stop is dropped.
    `on`: the stop as it is now."""
    applied = await db.rpc("device_stop", p_set=args.on, p_at=args.at.isoformat())
    return {"applied": applied, "on": (await db.select("system_state", id=1))[0]["emergency_stop"]}


@ops.op("talk", Talk)
async def talk(db: Db, args: Talk, caller: ops.Caller) -> dict:
    """Ask a device to start (or end) a voice conversation with Core. Answers once `voice` handled the request."""
    device = args.device or caller.device_id
    rows = await db.select("devices", id=device)
    if not rows:
        raise ops.not_found("Device", device)
    name = rows[0]["name"]
    if not args.end and not voice_gate.connected(rows[0]):
        raise ops.OpError("refused", f"{name} is not connected; open Clark on it and try again.")
    asked = await db.insert(
        "talk_requests",
        {
            "action": "end" if args.end else "start",
            "device_id": rows[0]["id"],
            "about": args.about and args.about.model_dump(mode="json"),
        },
    )
    until = time.monotonic() + TALK_SECONDS
    while (row := (await db.select("talk_requests", id=asked["id"]))[0])["handled_at"] is None:
        if time.monotonic() >= until:
            # taken back: a `voice` that starts later must not open a talk nobody waits for
            await db.update(
                "talk_requests", {"handled_at": "now", "result": "failed"}, id=asked["id"], is_null=("handled_at",)
            )
            raise ops.OpError("refused", "Clark's voice service did not answer. Try again.")
        await asyncio.sleep(0.2)
    if row["result"] == "offline":
        raise ops.OpError("refused", f"{name} has no voice connection; open Clark on it and try again.")
    if row["result"] == "failed":
        raise ops.OpError("refused", "The talk did not start. Try again.")
    return {}
