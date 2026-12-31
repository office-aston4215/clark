"""The triggers table: validation, creation and removal (D-AO, D-AP). Webhook secrets live only in keyring."""

import contextlib
import logging
import math
import re
import secrets
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import keyring
from cronsim import CronSim, CronSimError
from keyring.errors import PasswordDeleteError

from clark.common.config import KEYRING_SERVICE
from clark.common.files import PathRefused, inside
from clark.common.text import PACKAGE, printable
from clark.kernel import google
from clark.kernel.permissions import (
    allowed_devices,
    allowed_mcp,
    allowed_paths,
    approval_required,
    health_allowed,
)
from clark.kernel.proc import remove_agent_files
from clark.protocol import contracts
from clark.protocol.contracts import HANDHELD
from clark.trigger import calendar, events, schedule

# Not the raw input time: `in_use` is derived from it.
DEVICE_FIELDS = (*(f for f in contracts.STATE_FIELDS if f != "last_input_at"), "in_use")
PLACE_EVENTS = ("enter", "leave")
NETWORK_VALUES = ("wifi", "cellular", "ethernet", "bluetooth", "none")
APP_NAME_MAX = 200  # a package or process name is far shorter; this only bounds a pasted blob
FIELDS = {
    "gmail": {"account", "label", "from"},
    "calendar": {"account", "calendar", "before_minutes", "on"},
    "schedule": {"cron", "at", "timezone"},
    "webhook": {"auth"},
    "device": {"device", "field", "value", "below", "above", "on", "between", "timezone"},
    "manual": set(),
    "file_watch": {"folder", "glob", "on"},
    "monitor": {"server", "tool", "args", "every"},
    "notification": {"app"},
    "health": {"kind", "above", "below", "for_minutes", "value"},
}
KINDS = tuple(FIELDS)
AUTHS = ("hmac", "token")
FILE_CHANGES = ("created", "changed", "removed")
CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
SENDER = re.compile(r"[^@\s<>]*@[^@\s<>]+")  # an address, or `@domain` for everyone there
NOTE_MAX = 2000  # characters of a trigger's note: room for a paragraph, not for a pasted document
log = logging.getLogger("clark.trigger.store")


class TriggerError(ValueError):
    """A refusal in words for the owner or the model."""


def secret_name(trigger_id: str) -> str:
    return f"webhook:{trigger_id}"


def _shown(value) -> str:
    return printable(str(value), newlines=False)


async def _agent(db, slug: str) -> dict:
    rows = await db.select("agents", slug=slug)
    if not rows:
        raise TriggerError(f"Agent '{_shown(slug)}' does not exist.")
    return rows[0]


async def _creator(db, agent_id: str, target: dict) -> dict:
    """The row of an Agent that makes a trigger for another one: waking it needs what a message to it needs, a route or
    a place next to it in the tree, Core included."""
    rows = await db.select("agents", id=agent_id)
    if not rows:
        raise TriggerError("The creating Agent does not exist.")
    if not await db.rpc("agent_reaches", p_from=agent_id, p_to=target["id"]):
        raise TriggerError(
            f"No route from {rows[0]['slug']} to {target['slug']}: another Agent needs a route, or to be "
            "the parent or child of the one that makes the trigger."
        )
    return rows[0]


def note_text(value) -> str | None:
    """A trigger's note: what to do when it fires, in the words of whoever made the trigger. None or blank: no note.
    It is never trimmed silently — a cut instruction is worse than a refused one."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TriggerError("note must be text.")
    note = value.strip()
    if not note:
        return None
    if len(note) > NOTE_MAX:
        raise TriggerError(
            f"note is {len(note)} characters; at most {NOTE_MAX} are kept. Say the task in short and "
            "leave the detail to a memory."
        )
    return note


def _text(spec: dict, key: str, default: str | None = None) -> str:
    value = spec.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise TriggerError(f"spec.{key} must be a non-empty string.")
    return value.strip()


async def _google_spec(db, agent: dict, kind: str, spec: dict) -> dict:
    account = _text(spec, "account")
    if account not in await google.accounts(db):
        raise TriggerError(f"{_shown(account)} is not a connected Google account (see the Connections page).")
    if account not in google.allowed_accounts(agent):
        raise TriggerError(
            f"Agent '{agent['slug']}' has no permission for {_shown(account)}: add it to permissions.google_accounts first."
        )
    if kind == "gmail":
        return {"account": account, "label": _text(spec, "label", "INBOX")} | _senders(spec)
    name = _text(spec, "calendar", "primary")
    try:
        google.path_segment(name)  # "." or ".." would send every call to another endpoint
    except ValueError as e:
        raise TriggerError(f"spec.calendar: {e}.") from e
    out: dict = {"account": account, "calendar": name}
    if "before_minutes" in spec:
        out["before_minutes"] = _before(spec["before_minutes"])
    if "on" in spec and spec["on"] == [] and "before_minutes" not in spec:
        raise TriggerError("spec.on may be empty only with spec.before_minutes: else nothing ever fires.")
    return out | _changes(spec, calendar.CHANGES, empty=True)


def _senders(spec: dict) -> dict:
    """`from`: whose mail fires, as addresses or `@domain`; absent is everyone's."""
    if "from" not in spec:
        return {}
    senders = spec["from"]
    if not isinstance(senders, list) or not senders:
        raise TriggerError("spec.from must be a non-empty list of email addresses or @domains.")
    for s in senders:
        if not isinstance(s, str) or not SENDER.fullmatch(s.strip()):
            raise TriggerError(f"spec.from: '{_shown(s)}' is not an email address or @domain.")
    return {"from": list(dict.fromkeys(s.strip().lower() for s in senders))}


def _changes(spec: dict, known: tuple[str, ...], empty: bool = False) -> dict:
    """`on`: which of the source's changes fire; absent, or every one of them named, is all."""
    if "on" not in spec:
        return {}
    on = spec["on"]
    if not isinstance(on, list) or not (on or empty) or any(c not in known for c in on):
        raise TriggerError(f"spec.on must be a list of {', '.join(known)}.")
    return {} if set(on) == set(known) else {"on": [c for c in known if c in on]}


def _before(value) -> list:
    """The lead times of calendar.upcoming events: a non-empty list of positive numbers, sorted, without repeats."""
    ok = (
        isinstance(value, list)
        and value
        and all(isinstance(m, int | float) and not isinstance(m, bool) and math.isfinite(m) and m > 0 for m in value)
    )
    if not ok:
        raise TriggerError("spec.before_minutes must be a non-empty list of positive numbers (minutes).")
    return sorted({int(m) if m == int(m) else m for m in value})


async def _zone(db, spec: dict) -> tuple[str, ZoneInfo]:
    name = _text(spec, "timezone", await db.setting("schedules.default_timezone"))
    try:
        return name, ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise TriggerError(f"Unknown time zone '{_shown(name)}' (use an IANA name).") from None


async def next_runs(db, spec, count: int) -> dict:
    """The next `count` times of a schedule as it would be stored, and its time zone: what the app previews. An `at`
    in the past has none."""
    if not isinstance(spec, dict) or set(spec) - FIELDS["schedule"]:
        raise TriggerError("spec must hold only cron or at, and timezone.")
    spec = await _schedule_spec(db, spec)
    slots = schedule.upcoming(spec, datetime.now(UTC), count)
    return {"next": [s.isoformat() for s in slots], "timezone": spec["timezone"]}


async def _schedule_spec(db, spec: dict) -> dict:
    if ("cron" in spec) == ("at" in spec):
        raise TriggerError("A schedule needs exactly one of spec.cron or spec.at.")
    name, zone = await _zone(db, spec)
    if "cron" in spec:
        cron = _text(spec, "cron")
        try:
            CronSim(cron, datetime.now(zone))
        except CronSimError as e:
            raise TriggerError(f"Invalid cron expression '{_shown(cron)}': {e}") from None
        return {"cron": cron, "timezone": name}
    at = _text(spec, "at")
    try:
        when = datetime.fromisoformat(at)
    except ValueError:
        raise TriggerError(f"spec.at '{_shown(at)}' is not an ISO datetime.") from None
    when = when if when.tzinfo else when.replace(tzinfo=zone)
    return {"at": when.isoformat(), "timezone": name}


async def _device_spec(db, spec: dict) -> dict:
    field = spec.get("field")
    if field not in DEVICE_FIELDS:
        raise TriggerError(f"spec.field must be one of {', '.join(DEVICE_FIELDS)}.")
    out = {"field": field}
    if "device" in spec:
        try:
            out["device"] = str(uuid.UUID(str(spec["device"])))
        except ValueError:
            raise TriggerError("spec.device must be a device id (a UUID).") from None
    thresholds = {k for k in ("below", "above") if k in spec}
    if ("on" in spec) != (field == "place"):
        raise TriggerError("spec.on (enter or leave) is needed for the place field, and only for it.")
    if field != "place" and ("between" in spec or "timezone" in spec):
        raise TriggerError("spec.between and spec.timezone are only for the place field.")
    if field == "place":
        if spec["on"] not in PLACE_EVENTS:
            raise TriggerError(f"spec.on must be one of {', '.join(PLACE_EVENTS)}.")
        if thresholds:
            raise TriggerError("spec.below and spec.above are only for the battery field, not place.")
        known = {p["name"] for p in await db.setting("notify.places") or []}
        value = spec.get("value")
        if not isinstance(value, str) or value not in known:
            raise TriggerError(f"Unknown place '{_shown(value)}'; add it on Devices → Places")
        out |= {"value": value, "on": spec["on"]}
        if "between" not in spec:
            if "timezone" in spec:
                raise TriggerError("spec.timezone goes with spec.between.")
            return out
        hours = spec["between"]
        ok = (
            isinstance(hours, list)
            and len(hours) == 2
            and all(isinstance(h, str) and CLOCK.fullmatch(h) for h in hours)
        )
        if not ok or hours[0] == hours[1]:
            raise TriggerError('spec.between must be two different times of day, as ["07:00", "10:30"].')
        return out | {"between": hours, "timezone": (await _zone(db, spec))[0]}
    if field == "battery":
        if len(thresholds) != 1 or "value" in spec:
            raise TriggerError("A battery trigger needs exactly one of spec.below or spec.above (and no spec.value).")
        key = thresholds.pop()
        if not isinstance(spec[key], int) or isinstance(spec[key], bool) or not 1 <= spec[key] <= 99:
            raise TriggerError(f"spec.{key} must be a whole number of percent, 1 to 99.")
        out[key] = spec[key]
    elif thresholds:
        raise TriggerError(f"spec.below and spec.above are only for the battery field, not {field}.")
    elif "value" in spec or field == "network":
        value = spec.get("value")
        if field == "unlock":
            if value not in contracts.UNLOCK_VALUES:
                raise TriggerError(f"spec.value for unlock must be one of {', '.join(contracts.UNLOCK_VALUES)}.")
        elif field == "network":
            if value not in NETWORK_VALUES:
                raise TriggerError(f"spec.value for network must be one of {', '.join(NETWORK_VALUES)}.")
        elif field == "foreground_app":
            if not isinstance(value, str) or not value.strip() or len(value) > APP_NAME_MAX or not value.isprintable():
                raise TriggerError(
                    f"spec.value for foreground_app must be a package or process name of at most {APP_NAME_MAX} printable characters."
                )
        elif not isinstance(value, bool):
            raise TriggerError(f"spec.value for {field} must be true or false.")
        out["value"] = value
    return out


def _file_spec(agent: dict, spec: dict) -> dict:
    """The folder must exist and lie inside the Agent's permissions.paths (resolved, so a link cannot lead out)."""
    folder = _text(spec, "folder")
    try:
        path = inside(folder, allowed_paths(agent))
    except PathRefused:
        raise TriggerError(
            f"{_shown(folder)} is outside Agent '{agent['slug']}' permissions.paths: add its folder there first."
        ) from None
    if not path.is_dir():
        raise TriggerError(f"{_shown(folder)} is not an existing folder.")
    return {"folder": str(path), "glob": _text(spec, "glob", "*")} | _changes(spec, FILE_CHANGES)


async def _monitor_spec(db, agent: dict, spec: dict) -> dict:
    """Ruling 5: the server is in the Agent's permissions.mcp and configured, and the tool needs no approval."""
    server, tool = _text(spec, "server"), _text(spec, "tool")
    if server not in allowed_mcp(agent):
        raise TriggerError(
            f"Agent '{agent['slug']}' has no permission for MCP server {_shown(server)}: add it to permissions.mcp first."
        )
    if not await db.select("mcp_servers", name=server, enabled=True):
        raise TriggerError(f"MCP server {_shown(server)} is not configured or is disabled (see the Connections page).")
    if f"mcp.{server}.{tool}" in approval_required(agent):
        raise TriggerError(
            f"mcp.{_shown(server)}.{_shown(tool)} needs approval for Agent '{agent['slug']}'; a monitor cannot ask."
        )
    args = spec.get("args", {})
    if not isinstance(args, dict):
        raise TriggerError("spec.args must be a JSON object.")
    every = spec.get("every")
    if isinstance(every, bool) or not isinstance(every, int | float) or not math.isfinite(every) or every <= 0:
        raise TriggerError("spec.every must be a positive number of seconds.")
    return {"server": server, "tool": tool, "args": args, "every": every}


async def _notification_spec(db, agent: dict, spec: dict) -> dict:
    """`app` is a package name or `*`; the Agent must be allowed a phone, or no event could ever be delivered (ruling
    13)."""
    app = _text(spec, "app")
    if app != "*" and not PACKAGE.fullmatch(app):
        raise TriggerError("spec.app must be an app's package name (letters, digits, _ and .) or *.")
    if not await db.select("devices", in_={"id": allowed_devices(agent), "platform": HANDHELD}):
        raise TriggerError(f"Agent '{agent['slug']}' lists no phone or watch: add one to permissions.devices first.")
    return {"app": app}


def _health_spec(agent: dict, spec: dict) -> dict:
    if not health_allowed(agent):
        raise TriggerError(f"Agent '{agent['slug']}' may not read health data: turn on Health data on its page first.")
    kind = spec.get("kind")
    if kind == "sleep":
        if set(spec) != {"kind", "value"} or spec["value"] not in ("asleep", "awake"):
            raise TriggerError("A sleep trigger needs spec.value, asleep or awake, and nothing else.")
        return spec
    if kind not in ("heart_rate", "blood_oxygen", "blood_pressure", "steps"):
        raise TriggerError("spec.kind must be heart_rate, blood_oxygen, blood_pressure, steps or sleep.")
    if ("above" in spec) == ("below" in spec) or "value" in spec or (kind == "steps" and "below" in spec):
        raise TriggerError("Give exactly one of spec.above or spec.below (steps: only above), and no spec.value.")
    if "for_minutes" in spec and kind != "heart_rate":
        raise TriggerError("spec.for_minutes is only for heart_rate.")
    for key in set(spec) - {"kind"}:
        number = spec[key]
        if isinstance(number, bool) or not isinstance(number, int | float) or not math.isfinite(number) or number <= 0:
            raise TriggerError(f"spec.{key} must be a positive number.")
    if spec.get("for_minutes", 0) > 1440:
        raise TriggerError("spec.for_minutes must be at most 1440 (a day).")
    return spec


async def checked(db, agent: dict, kind: str, spec, creator: dict | None = None) -> dict:
    """`spec` as it is stored for a trigger of `kind` that wakes `agent`, or a refusal. `creator`: the Agent that makes
    it, when it is another one."""
    if kind not in KINDS:
        raise TriggerError(f"Unknown trigger kind '{_shown(kind)}' (one of {', '.join(KINDS)}).")
    if not isinstance(spec, dict):
        raise TriggerError("spec must be a JSON object.")
    unknown = set(spec) - FIELDS[kind]
    if unknown:
        raise TriggerError(
            f"Unknown spec field(s) for {kind}: {', '.join(sorted(map(str, unknown)))}. "
            f"Allowed: {', '.join(sorted(FIELDS[kind]))}."
        )
    if kind in ("gmail", "calendar"):
        return await _google_spec(db, agent, kind, spec)
    if kind == "schedule":
        return await _schedule_spec(db, spec)
    if kind == "device":
        return await _device_spec(db, spec)
    if kind == "file_watch":
        return _file_spec(agent, spec)
    if kind == "monitor":
        if creator is not None:
            await _monitor_spec(db, creator, spec)
        return await _monitor_spec(db, agent, spec)
    if kind == "notification":
        return await _notification_spec(db, agent, spec)
    if kind == "health":
        return _health_spec(agent, spec)
    if kind == "manual":
        return {}
    auth = spec.get("auth", "hmac")
    if auth not in AUTHS:
        raise TriggerError("spec.auth must be 'hmac' or 'token'.")
    return {"auth": auth}


async def create(
    db, *, agent_slug: str, kind: str, spec: dict, created_by: str | None, note: str | None = None
) -> tuple[dict, str | None]:
    """Validates and inserts. Returns the row and, for a webhook, its new secret (shown to the owner only).
    `created_by` is the creating Agent's id, None for the owner. An Agent needs a route to another Agent it makes a
    trigger for, and a monitor's tool must be one it may call itself: the target would run it with its arguments.
    `note` says what to do when it fires; every event it emits carries it, fenced (D-AG)."""
    note = note_text(note)
    if kind not in KINDS:  # before the Agent is read
        raise TriggerError(f"Unknown trigger kind '{_shown(kind)}' (one of {', '.join(KINDS)}).")
    agent = await _agent(db, agent_slug)
    creator = None if created_by in (None, agent["id"]) else await _creator(db, created_by, agent)
    spec = await checked(db, agent, kind, spec, creator)
    # `note_by_owner` goes with the note and is never read from `created_by`: that goes null when its Agent is
    # removed, and the note would then read as the owner's words.
    row = await db.insert(
        "triggers",
        {
            "agent_id": agent["id"],
            "kind": kind,
            "spec": spec,
            "created_by": created_by,
            "note": note,
            "note_by_owner": created_by is None,
        },
    )
    if kind != "webhook":
        return row, None
    secret = secrets.token_hex(32)
    try:
        keyring.set_password(KEYRING_SERVICE, secret_name(row["id"]), secret)
    except Exception:
        await db.delete("triggers", id=row["id"])
        raise
    return row, secret


def _same(old: dict, new: dict, *keys: str) -> bool:
    return all(old.get(k) == new.get(k) for k in keys)


def edited_cursor(row: dict, spec: dict, now: datetime) -> dict:
    """The cursor of a trigger whose spec becomes `spec`: the source's position stays while it reads the same thing,
    else the trigger starts from now, as one enabled again does (D-AR, `triggers_enable`). `edited_at` makes a
    new cursor differ from an empty one, so a read in flight under the old spec never stores over it."""
    kind, old, cursor = row["kind"], row["spec"], row["cursor"]
    fresh = {"edited_at": now.isoformat()}
    if spec == old:
        return cursor
    if kind == "schedule":
        return {"last_slot": now.isoformat()} if "cron" in spec else fresh
    if kind == "health":
        return {"enabled_at": now.isoformat()}
    if kind == "gmail" and _same(old, spec, "account"):
        if _same(old, spec, "label"):
            return cursor
        # the watch is the account's and still on: kept, to be renewed for the new label or stopped
        return fresh | {k: cursor[k] for k in ("watch_renewed_at", "watch_labels") if k in cursor}
    if kind == "calendar" and _same(old, spec, "account", "calendar"):
        if _same(old, spec, "before_minutes"):
            return cursor
        # the channel stays, to be stopped when the new one opens; the stored events were read for the old lead time
        return {k: v for k, v in cursor.items() if k not in ("sync_token", "synced_at", "upcoming")}
    if kind == "file_watch":
        if _same(old, spec, "folder", "glob"):
            return cursor
        # `gen` stays: it is in the dedup keys, and the events of the old spec still hold theirs
        return fresh | {k: cursor[k] for k in ("gen",) if k in cursor}
    if kind == "monitor" and _same(old, spec, "server", "tool", "args"):
        return cursor
    return fresh if kind in ("gmail", "calendar", "monitor") else cursor


async def edit(
    db, trigger_id: str, spec, api_for=google.GoogleApi, *, note: str | None = None, keep_note: bool = False
) -> dict:
    """The owner's change of a trigger: its spec, checked as a new one's, and its note (theirs from then on). Its id,
    kind, Agent, maker, URL and secret stay, and so does whether it is on. What it was reading for the old account or
    calendar is stopped."""
    note = note_text(note)
    rows = await db.select("triggers", id=check_id(trigger_id))
    if not rows:
        raise TriggerError(f"No trigger {trigger_id}.")
    row = rows[0]
    agent = (await db.select("agents", id=row["agent_id"]))[0]
    new = await checked(db, agent, row["kind"], spec)
    now, values = datetime.now(UTC), {}
    if not keep_note and note != row.get("note"):
        values |= {"note": note, "note_by_owner": True}
    if new != row["spec"]:
        if "at" in new and datetime.fromisoformat(new["at"]) <= now:
            raise TriggerError("spec.at has passed: choose a time to come.")
        # One write, so no source ever reads the new spec with the old position.
        # ponytail: a cursor stored between the read above and this write is lost; at worst a Calendar channel opened in
        # that moment lapses by itself. A compare-and-set of both columns needs a function in the database.
        values |= {"spec": new, "problem": None, "cursor": edited_cursor(row, new, now)}
    if not values:
        return row
    done = await db.update("triggers", values, id=trigger_id)
    if not done:
        raise TriggerError(f"No trigger {trigger_id}.")
    if row["kind"] in ("gmail", "calendar") and not _same(row["spec"], new, "account", "calendar"):
        await _let_go(db, row, api_for)
    return done[0]


async def listing(db, agent_slug: str | None = None) -> list[dict]:
    if agent_slug is None:
        return await db.select("triggers", order="created_at")
    return await db.select("triggers", order="created_at", agent_id=(await _agent(db, agent_slug))["id"])


def check_id(trigger_id: str) -> str:
    try:
        uuid.UUID(trigger_id)
    except (ValueError, AttributeError, TypeError):
        raise TriggerError(f"'{_shown(trigger_id)}' is not a trigger id.") from None
    return trigger_id


async def set_enabled(db, trigger_id: str, enabled: bool) -> dict:
    """Enabling again resets the trigger's position in the database (D-AR)."""
    rows = await db.update("triggers", {"enabled": enabled}, id=check_id(trigger_id))
    if not rows:
        raise TriggerError(f"No trigger {trigger_id}.")
    return rows[0]


async def fire(db, trigger_id: str, body: str | None) -> dict:
    """One event for an enabled manual trigger, every call a new one."""
    rows = await db.select("triggers", id=check_id(trigger_id))
    if not rows or rows[0]["kind"] != "manual" or not rows[0]["enabled"]:
        raise TriggerError(f"No enabled manual trigger {_shown(trigger_id)} (the Agents page lists the triggers).")
    text = f"Manual trigger {trigger_id}" + (f"\n{body}" if body else "")
    event = await events.emit(db, rows[0], dedup=str(uuid.uuid4()), body=text, payload={"body": body})
    if event is None:
        raise TriggerError(f"Trigger {trigger_id} was disabled or removed meanwhile.")
    return event


async def _may_remove(db, trigger_id: str, agent_id: str) -> None:
    """An Agent removes a trigger it created, and one another Agent made to wake it: a trigger that keeps firing with
    nothing to do is the woken Agent's to clear (owner decision 2026-12-27 18:29). A trigger the owner made stays the
    owner's, whoever it wakes: only they or Core (`human_channel`) remove it. `created_by` is null for the owner's,
    and also for one whose Agent has been removed since (ON DELETE SET NULL), so that one is the owner's too."""
    rows = await db.select("triggers", id=check_id(trigger_id))
    if not rows:
        return  # a missing one is refused by the delete
    row = rows[0]
    if row["created_by"] == agent_id or (row["created_by"] is not None and row["agent_id"] == agent_id):
        return
    if not await db.select("agents", id=agent_id, human_channel=True):
        raise TriggerError(
            f"Trigger {trigger_id} was made by the owner; only the owner or Core may remove it."
            if row["created_by"] is None
            else f"Trigger {trigger_id} was not made by you and does not wake you; only its creator, the Agent it wakes "
            "or Core may remove it."
        )


async def remove(db, trigger_id: str, api_for=google.GoogleApi, *, by: str | None = None) -> None:
    """Deletes the row and the webhook secret. The last gmail trigger of an account stops its Gmail watch; a calendar
    trigger stops its channel. A failed stop is logged only. `by`: the id of the Agent that asks (`_may_remove`);
    None is the owner or Clark itself."""
    if by is not None:
        await _may_remove(db, trigger_id, by)
    deleted = await db.delete("triggers", id=check_id(trigger_id))
    if not deleted:
        raise TriggerError(f"No trigger {trigger_id}.")
    with contextlib.suppress(PasswordDeleteError):  # not a webhook, or already gone
        keyring.delete_password(KEYRING_SERVICE, secret_name(trigger_id))
    await _let_go(db, deleted[0], api_for)


async def _let_go(db, row: dict, api_for) -> None:
    """Ends what Google keeps for a trigger that no longer reads it: its Calendar channel, or its account's Gmail watch
    when no other trigger reads that account."""
    if row["kind"] == "calendar":
        await calendar.stop_channel(api_for(row["spec"]["account"]), row["cursor"])
        return
    if row["kind"] != "gmail":
        return
    account = row["spec"]["account"]
    if any(r["spec"]["account"] == account for r in await db.select("triggers", kind="gmail", enabled=True)):
        return
    # Imported here: the Pub/Sub client gmail loads is for `system`, not for every caller of `remove`.
    from clark.trigger import gmail

    # A failed stop is logged; the watch lapses within 7 days, its notifications find no trigger and are acked.
    await gmail.stop(db, account, api_for, [row], retry=False)


async def remove_agent(db, agent: dict, api_for=google.GoogleApi) -> None:
    """D-AS: each of the Agent's triggers goes through `remove` first (the cascade would leave the webhook secret,
    the Calendar channel and the Gmail watch behind), then the row (cascading to the rest of its rows), then its
    process's heartbeat row (keyed by name, no foreign key) and its files (`proc.remove_agent_files`: logs, and the
    default workspace folder with its Claude Code sessions). A running process may still write or hold them until the
    supervisor stops it; the supervisor removes them again then."""
    for _ in range(2):  # the second read takes a trigger created meanwhile (Core may add one during the removal)
        for row in await db.select("triggers", agent_id=agent["id"]):
            with contextlib.suppress(TriggerError):  # removed meanwhile by another path, which did the same work
                await remove(db, row["id"], api_for)
    await db.delete("agents", id=agent["id"])
    name = f"agent:{agent['slug']}"
    await db.delete("heartbeats", kind="process", id=name)
    remove_agent_files(agent)


def describe(row: dict, agents: dict[str, str]) -> str:
    """One line for the owner or the model; never the secret, and never the note's words: the note is text someone
    else wrote, and this line is read unfenced. The event the trigger emits carries it, fenced."""
    spec = row["spec"]
    detail = ", ".join(f"{k}={spec[k]}" for k in sorted(spec))
    flags = (
        ("" if row["enabled"] else " [disabled]")
        + (" [has a note]" if row.get("note") else "")
        + (f" [problem: {row['problem']}]" if row.get("problem") else "")
    )
    agent = agents.get(row["agent_id"], row["agent_id"])
    return printable(f"{row['id']} {row['kind']} -> {agent}: {detail}{flags}", newlines=False)
