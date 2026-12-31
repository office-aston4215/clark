"""The Devices page: the devices with their state, sessions and recipes, home and the
named places (D-AY), and the credentials of Computer Use and Phone Use (D-CP; values sealed, write-only)."""

import asyncio
import json
import math
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from keyring.errors import KeyringError
from pydantic import Field

from clark.common import credentials
from clark.connectors.web_guard import UrlRefused, guarded_client
from clark.kernel import agents, voice_gate
from clark.kernel.db import Db
from clark.kernel.permissions import allowed_credentials, allowed_devices
from clark.kernel.rows import Row
from clark.ui_api import ops, views
from clark.ui_api.models import Sealed, opened

# Android's own numbers (developer.android.com, geofencing): 100 geofences per app and device user; a radius under
# 100 m is too inaccurate to be useful (Wi-Fi location is good to about 50 m). The cap is Android's, not the
# owner's (D-Z); a smaller radius is only warned about.
GEOFENCE_LIMIT = 100
RADIUS_MIN_M = 100
CRED_NAME = r"^[a-z0-9][a-z0-9._-]{0,63}$"


async def _last(db: Db, device: str) -> dict | None:
    q = (
        db.client.table("device_sessions")
        .select("goal,outcome,ended_at")
        .eq("device_id", device)
        .not_.is_("ended_at", "null")
    )
    rows = cast(list[dict], (await q.order("ended_at", desc=True).limit(1).execute()).data)
    return rows[0] if rows else None


def _screen(d: Row) -> str | None:
    """What the device said about its screen; None: it never did."""
    if d["locked"]:
        return "locked"
    return None if d["screen_on"] is None else "on" if d["screen_on"] else "off"


def _device(
    d: Row, now: datetime, session: dict | None, last: dict | None, agents: list[dict], home: dict | None
) -> dict:
    at_home, place = voice_gate.whereabouts(d, home)
    holds = d.get("owner_until") and datetime.fromisoformat(d["owner_until"]) > now
    return {
        "id": d["id"],
        "name": d["name"],
        "platform": d["platform"],
        "connected": voice_gate.connected(d),
        "state": [f for f in ("screen_on", "locked", "earphones") if d[f]] + ["at_home"] * at_home,
        "owner_until": d["owner_until"] if holds else None,
        "fcm": bool(d["fcm_token"]),
        "control": d["control"],
        "capabilities": d["capabilities"],
        "battery": d["battery"],
        "network": d["network"],
        "place": place,
        "worn": d["worn"],
        "screen": _screen(d),
        "session": session,
        "last": last,
        "front": d["foreground_app"],
        "input_at": d["last_input_at"],
        "agents": [a["name"] for a in agents if d["id"] in allowed_devices(a)],
        "paired_at": d["created_at"],
        "seen_at": d["disconnected_at"] or d["state_at"],
    }


def _apps(devices: Sequence[Row], recipes: list[dict], creds: list[dict]) -> list[str]:
    """The apps Clark knows by the exact name a credential is bound to (an image name on Windows, a package on Android):
    in front of a device now, where a recipe ended, or bound already. No device reports what is installed on it."""
    names = {d["foreground_app"] for d in devices} | {(r["final"] or {}).get("app") for r in recipes}
    names |= {a for c in creds for a in c["apps"]}
    return sorted(n for n in names if n and credentials.APP.fullmatch(n) and n.lower() not in credentials.BROWSERS)


async def _used(db: Db, recipe: dict, devices: Sequence[Row]) -> int:
    """How many sessions followed the recipe: those begun since it was saved, so not the one it was saved from."""
    ids = [d["id"] for d in devices if d["platform"] == recipe["platform"]]
    if not ids:
        return 0
    since = {"started_at": recipe["created_at"]}
    return await ops.count(db, "device_sessions", gt=since, in_={"device_id": ids}, recipe=recipe["name"])


async def _view(db: Db, args: dict) -> dict:
    now = datetime.now(UTC)
    (
        (rows, creds, agents),
        (home, places),
        (open_, recipes),
    ) = await asyncio.gather(  # in groups: `gather` types six at most
        asyncio.gather(
            db.select("devices", order="created_at"),
            db.select("credentials", order="name"),
            db.select("agents", order="name"),
        ),
        asyncio.gather(db.setting("notify.home"), db.setting("notify.places")),
        asyncio.gather(db.select("device_sessions", is_null=("ended_at",)), db.select("device_recipes", order="name")),
    )
    last = await asyncio.gather(*(_last(db, d["id"]) for d in rows))
    used = await asyncio.gather(*(_used(db, r, rows) for r in recipes))
    names, on = {a["id"]: a["name"] for a in agents}, [a for a in agents if a["enabled"]]
    # one per device (unique index)
    running = {
        s["device_id"]: {
            "id": s["id"],
            "agent": names.get(s["agent_id"]),
            "goal": s["goal"],
            "started_at": s["started_at"],
        }
        for s in open_
    }
    return {
        "devices": [
            _device(d, now, running.get(d["id"]), ended, on, home) for d, ended in zip(rows, last, strict=True)
        ],
        "home": home,
        "places": places or [],
        "recipes": [
            {k: r[k] for k in ("platform", "name", "app", "used_at")} | {"steps": len(r["steps"]), "used": n}
            for r, n in zip(recipes, used, strict=True)
        ],
        "apps": _apps(rows, recipes, creds),
        "credentials": [
            {k: r[k] for k in ("name", "parts", "apps", "sites")}
            | {"agents": [a["name"] for a in on if r["name"] in allowed_credentials(a)]}
            for r in creds
        ],
    }


# connected goes stale on its own
views.VIEWS["devices"] = views.ViewSpec(("devices", "settings", "device_sessions", "agents"), _view, every=30)


@ops.op("device.rm", ops.Id)
async def device_rm(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    """It stays removed until a new sign-in; device-link and ui-api close its open connections (4003)."""
    if not await db.select("devices", id=args.id):
        raise ops.not_found("Device", args.id)
    await db.upsert("removed_devices", {"id": args.id, "removed_at": "now"})
    await db.delete("devices", id=args.id)
    return {}


def _fence_room(places: int, home: bool) -> None:
    """Home and the places are each a geofence on the phone, and Android refuses the 101st (every fence then stops)."""
    if places + home > GEOFENCE_LIMIT:
        raise ops.OpError(
            "refused",
            f"Android allows {GEOFENCE_LIMIT} geofences per app; home and the places "
            f"together would use {places + home}.",
        )


class Fence(ops.Args):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    radius: float = Field(150, gt=0)  # meters


def _warning(radius: float) -> str | None:
    return f"Android geofences are unreliable below {RADIUS_MIN_M:g} m." if radius < RADIUS_MIN_M else None


@ops.op("device.home", Fence)
async def device_home(db: Db, args: Fence, caller: ops.Caller) -> dict:
    _fence_room(len(await db.setting("notify.places") or []), True)
    await db.update(
        "settings", {"value": {"lat": args.lat, "lon": args.lon, "radius_m": args.radius}}, key="notify.home"
    )
    return {"warning": _warning(args.radius)}


@ops.op("device.home.clear", ops.NoArgs)
async def device_home_clear(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    await db.rpc("setting_set", p_key="notify.home", p_value=None)  # a JSON null, not SQL NULL
    return {}


@ops.op("health.clear", ops.NoArgs)
async def health_clear(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    """Every stored health sample, for good. What an Agent already read stays in its conversation. What a device
    sends again of the time before is not stored; today's steps come back as the whole day's count."""
    count = await db.rpc("health_clear")
    await ops.audit(db, caller, "health.clear")
    return {"count": count}


class Place(Fence):
    name: str = Field(min_length=1)
    radius: float = Field(gt=0)
    speak: bool | None = None  # reports may be spoken there; absent: as it was, off for a new place


@ops.op("device.place.add", Place)
async def place_add(db: Db, args: Place, caller: ops.Caller) -> dict:
    """Adds a place, or replaces the one with this name (keeping its position)."""
    if not args.name.isprintable() or args.name != args.name.strip():
        raise ops.OpError("invalid", "A place name is printable characters without spaces at the start or end.")
    if args.name.casefold() == "home":
        raise ops.OpError("invalid", "Home is set on its own; give this place another name.")
    home = await db.setting("notify.home") is not None

    def added(now: list[dict] | None) -> list[dict]:
        places = now or []
        _fence_room(len({p["name"] for p in places} | {args.name}), home)
        was = next((p.get("speak", False) for p in places if p["name"] == args.name), False)
        place = {
            "name": args.name,
            "lat": args.lat,
            "lon": args.lon,
            "radius_m": args.radius,
            "speak": was if args.speak is None else args.speak,
        }
        kept = [place if p["name"] == args.name else p for p in places]
        return kept if place in kept else [*kept, place]

    await ops.change_setting(db, "notify.places", added)
    return {"warning": _warning(args.radius)}


@ops.op("device.place.rm", ops.Name)
async def place_rm(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    def without(now: list[dict] | None) -> list[dict]:
        left = [p for p in now or [] if p["name"] != args.name]
        if len(left) == len(now or []):
            raise ops.not_found("Place", args.name)
        return left

    await ops.change_setting(db, "notify.places", without)
    left = [
        t["id"]
        for t in await db.select("triggers", kind="device")
        if t["spec"].get("field") == "place" and t["spec"].get("value") == args.name
    ]
    return {"orphaned_triggers": left}  # they stay and never fire


# --- an address to a position, by OpenStreetMap's Nominatim. Its usage policy
# (https://operations.osmfoundation.org/policies/nominatim/): no autocomplete (the app asks only on Search), at most one
# request a second, a User-Agent that names the application, answers kept, and the attribution shown (on the map).

NOMINATIM = "https://nominatim.openstreetmap.org/search"
SEARCH_EVERY = 1.0  # seconds between two requests
SEARCH_SECONDS = 15  # for a whole answer
SEARCH_BYTES = 256 * 1024  # five places are some 3 KB
SEARCH_KEPT = 64  # answers kept in memory
_search_turn = asyncio.Lock()
_search_at = -math.inf  # when the last request began
_searched: dict[str, list[dict]] = {}


def SEARCH_CLIENT() -> httpx.AsyncClient:  # a module hook the tests replace
    client = guarded_client(timeout=httpx.Timeout(10.0))
    client.headers["User-Agent"] = "Clark"
    return client


class PlaceSearch(ops.Args):
    text: str = Field(min_length=1, max_length=200)


def _found(body: bytes) -> list[dict]:
    """The answer's places; one without a name or a position on the earth is left out."""
    rows = json.loads(body)
    if not isinstance(rows, list):
        raise TypeError
    out = []
    for r in rows[:5]:
        try:
            name, lat, lon = str(r["display_name"]), float(r["lat"]), float(r["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if name.strip() and abs(lat) <= 90 and abs(lon) <= 180:  # NaN fails both
            out.append({"name": name[:300], "lat": lat, "lon": lon})
    return out


async def _nominatim(text: str) -> list[dict]:
    global _search_at
    async with _search_turn:
        await asyncio.sleep(max(0.0, _search_at + SEARCH_EVERY - time.monotonic()))
        _search_at = time.monotonic()
        async with (
            asyncio.timeout(SEARCH_SECONDS),
            SEARCH_CLIENT() as http,
            http.stream("GET", NOMINATIM, params={"q": text, "format": "jsonv2", "limit": 5}) as answer,
        ):
            answer.raise_for_status()
            body = b""
            async for chunk in answer.aiter_bytes():
                body += chunk
                if len(body) > SEARCH_BYTES:
                    raise ValueError
    return _found(body)


@ops.op("device.place.search", PlaceSearch, wakes=False)
async def place_search(db: Db, args: PlaceSearch, caller: ops.Caller) -> dict:
    """Up to five places an address or a name may mean. The text goes to OpenStreetMap and to nobody else."""
    text = " ".join(args.text.split())
    if not text:
        raise ops.OpError("invalid", "Enter an address or a name.")
    if text not in _searched:
        try:
            found = await _nominatim(text)
        except (httpx.HTTPError, UrlRefused, TimeoutError):
            raise ops.OpError(
                "failed", "The address search (OpenStreetMap) did not answer. Try again, or mark the place on the map."
            ) from None
        except (TypeError, ValueError):
            raise ops.OpError("failed", "The address search (OpenStreetMap) gave an unreadable answer.") from None
        if len(_searched) >= SEARCH_KEPT:
            _searched.pop(next(iter(_searched)))
        _searched[text] = found
    return {"places": _searched[text]}


class Recipe(ops.Args):
    platform: str
    name: str


@ops.op("device.recipe", Recipe, wakes=False)
async def recipe_read(db: Db, args: Recipe, caller: ops.Caller) -> dict:
    """A recipe's steps in words; a parameter stands in braces, as it is stored."""
    row = await db.one("device_recipes", columns="steps", platform=args.platform, name=args.name)
    if row is None:
        raise ops.not_found(f"The {args.platform} recipe", args.name)
    return {"steps": [t for s in row["steps"] if (t := _step(s, (s.get("locator") or {}).get("name")))]}


@ops.op("device.recipe.rm", Recipe)
async def recipe_rm(db: Db, args: Recipe, caller: ops.Caller) -> dict:
    if not await db.delete("device_recipes", platform=args.platform, name=args.name):
        raise ops.not_found(f"The {args.platform} recipe", args.name)
    return {}


class Sessions(ops.Page):
    device: str | None = None  # a device id


@ops.op("device.sessions", Sessions, wakes=False)
async def device_sessions(db: Db, args: Sessions, caller: ops.Caller) -> dict:
    """The Computer Use and Phone Use sessions, newest first, a page at a time (the table only grows); the first page
    has how many there are and how many began in the last 7 days."""
    eq: dict[str, Any] = {"device_id": args.device} if args.device else {}
    rows, agents = await asyncio.gather(
        ops.newest(
            db,
            "device_sessions",
            "started_at",
            args.limit,
            before=args.before,
            columns="id,started_at,ended_at,goal,task_id,device_id,agent_id,outcome",
            **eq,
        ),
        db.select("agents", columns="id,name"),
    )
    names = {a["id"]: a["name"] for a in agents}
    out = {
        "sessions": [
            {
                "id": r["id"],
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "goal": r["goal"],
                "task": r["task_id"],
                "device": r["device_id"],
                "agent": names.get(r["agent_id"]),
                "outcome": r["outcome"],
            }
            for r in rows
        ]
    }
    if args.before:
        return out
    week = {"started_at": (datetime.now(UTC) - timedelta(days=7)).isoformat()}
    total, lately = await asyncio.gather(
        ops.count(db, "device_sessions", **eq), ops.count(db, "device_sessions", gt=week, **eq)
    )
    return out | {"total": total, "week": lately}


VERBS: dict[str, str] = {
    "click": "Click",
    "double_click": "Double-click",
    "right_click": "Right-click",
    "long_press": "Press and hold",
    "toggle": "Switch",
    "expand": "Expand",
    "select": "Pick",
    "scroll": "Scroll",
    "click_at": "Click",
    "drag": "Drag",
    "back": "Go back",
    "home": "Go to the home screen",
    "focus": "Bring forward",
    "minimize": "Minimize",
    "maximize": "Maximize",
    "restore": "Restore",
    "close": "Close",
    "move": "Move the window",
    "resize": "Resize the window",
}


def _step(a: dict, on: str | None) -> str | None:
    """One action in words; None for one that changed nothing. A credential by its name, a link by its host."""
    match str(a.get("op")):
        case "look" | "wait":
            return None
        case "open_app":
            return f"Open {a.get('app')}"
        case "open_link":
            try:
                return f"Open {urlsplit(a.get('url') or '').hostname or 'a link'}"
            except ValueError:
                return "Open a link"
        case "key":
            return f"Press {a.get('keys')}"
        case "wait_text":
            return f"Wait for “{a.get('text')}”"
        case "keypad":
            return f"Enter the saved login {a.get('credential')} on the keypad"
        case "set_text" | "type" if a.get("part") == "code":
            return f"Type the code sent for {a['credential']}"
        case "set_text" | "type" if a.get("credential"):
            return f"Type the saved login {a['credential']}"
        case "set_text" | "type":
            return f"Type “{a.get('text')}”" + (f" in {on}" if on else "")
        case op:
            return f"{VERBS.get(op, op)}{f' {on}' if on else ''}{f' {a["direction"]}' if op == 'scroll' and a.get('direction') else ''}"


def words(steps: list[dict]) -> list[str]:
    """What a session did, for the owner: the actions that ran, a repeated one once."""
    out: list[str] = []
    for s in steps:
        if "replay" in s:
            ran = [] if s.get("stop") else [(s["action"], (s["action"].get("locator") or {}).get("name"))]
        else:
            actions = (s.get("actions") or [])[: s.get("done") or 0]
            ran = list(zip(actions, s.get("on") or [None] * len(actions)))
        for text in (_step(a, on) for a, on in ran):
            if text and (not out or out[-1] != text):
                out.append(text)
    return out


@ops.op("device.session", ops.Id, wakes=False)
async def device_session(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    """One session as it is opened on the page: what came of it and its steps in words."""
    row = await db.one("device_sessions", columns="result,recipe,steps", id=args.id)
    if row is None:
        raise ops.not_found("Device session", args.id)
    return {"result": row["result"], "recipe": row["recipe"], "steps": words(row["steps"])}


@ops.op("device.session.stop", ops.Id)
async def device_session_stop(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    """Asks one running session to stop; its task goes on. The session is over when its row has ended."""
    if not await db.update("device_sessions", {"stop_at": "now"}, is_null=("ended_at",), id=args.id):
        raise ops.not_found("Running device session", args.id)
    return {}


class Cred(ops.Args):
    name: str = Field(pattern=CRED_NAME)
    apps: list[str] | None = None  # null keeps them (edit)
    sites: list[str] | None = None
    user: Sealed | None = None
    password: Sealed | None = None
    totp: Sealed | None = None  # a seed or an otpauth:// URI


def _bindings(args: Cred) -> dict:
    """Each app and site checked here: the table joins the sites with commas, so one "a.com,b.com" would pass."""
    out = {}
    for key, rule, what in (
        ("apps", credentials.APP, "an app name"),
        ("sites", credentials.DOMAIN, "a lower-case domain"),
    ):
        values = getattr(args, key)
        if values is None:
            continue
        for v in values:
            if not rule.fullmatch(v):
                raise ops.OpError("invalid", f"'{v}' is not {what}.")
            if key == "apps" and v.lower() in credentials.BROWSERS:
                raise ops.OpError("invalid", "A browser is bound by its sites, not as an app.")
        out[key] = sorted(set(values))
    return out


async def _cred_write(db: Db, args: Cred, caller: ops.Caller, adding: bool) -> dict:
    bindings = _bindings(args)
    parts = {p: getattr(args, p) for p in credentials.PARTS if getattr(args, p) is not None}
    if adding and not parts:
        raise ops.OpError("invalid", "Choose what to store: a user, a password or a TOTP seed.")
    if not adding and not parts and not bindings:
        raise ops.OpError("invalid", "Nothing to change.")
    exists = bool(await db.select("credentials", name=args.name))
    if adding == exists:
        raise ops.OpError(
            "refused" if exists else "not_found",
            f"Credential '{args.name}' {'already exists' if exists else 'does not exist'}.",
        )
    try:
        entry = credentials.Entry() if adding else (credentials.load(args.name) or credentials.Entry())
        for part, value in parts.items():
            text = opened(value)
            setattr(entry, part, credentials.parse_totp(text) if part == "totp" else text)
    except credentials.CredentialError as e:
        raise ops.OpError("invalid", str(e)) from None
    try:
        credentials.store(args.name, entry)  # first: a keyring failure leaves no row
    except KeyringError as e:
        raise ops.OpError(
            "failed", f"The keyring refused the credential ({type(e).__name__}); nothing was saved."
        ) from None
    row = {"parts": entry.parts(), **bindings}
    try:
        if adding:
            await db.insert("credentials", {"name": args.name, "apps": [], "sites": [], **row})
        else:
            await db.update("credentials", {**row, "updated_at": datetime.now(UTC).isoformat()}, name=args.name)
    except BaseException:
        if adding:
            credentials.delete(args.name)  # no keyring entry without its row
        raise
    await ops.audit(db, caller, f"cred.{'add' if adding else 'edit'}", args.name)
    return {}


@ops.op("cred.add", Cred)
async def cred_add(db: Db, args: Cred, caller: ops.Caller) -> dict:
    return await _cred_write(db, args, caller, True)


@ops.op("cred.edit", Cred)
async def cred_edit(db: Db, args: Cred, caller: ops.Caller) -> dict:
    return await _cred_write(db, args, caller, False)


@ops.op("cred.rm", ops.Name)
async def cred_rm(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    if not await db.select("credentials", name=args.name):
        raise ops.not_found("Credential", args.name)
    credentials.delete(args.name)
    await db.delete("credentials", name=args.name)
    await ops.audit(db, caller, "cred.rm", args.name)
    return {}


# --- a sign-in the owner made on the Browser page (board W-45b)

SECOND_LEVEL = {"ac", "co", "com", "edu", "go", "gov", "ne", "net", "or", "org", "re"}  # as in kaist.ac.kr


class SignIn(ops.Args):
    site: str = Field(pattern=credentials.DOMAIN.pattern)  # the host whose page took the password
    user: Sealed | None = None
    password: Sealed


class SignInSave(SignIn):
    agent: str | None = None  # the Agent whose tab it was: it may use the new credential


def _site_name(site: str) -> str:
    """mail.example.com is `mail-example`, portal.kaist.ac.kr is `portal-kaist`."""
    labels = site.removeprefix("www.").split(".")
    drop = 2 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL else 1
    return re.sub(r"^[^a-z0-9]+", "", "-".join(labels[:-drop]))[:60] or "site"


async def _signed_in(db: Db, args: SignIn) -> dict:
    """What saving it would do: `state` new, changed or same, and the credential's name."""
    user, password = opened(args.user) if args.user else None, opened(args.password)
    rows = await db.select("credentials", order="name")
    try:
        here = [
            (row["name"], entry)
            for row in rows
            if credentials.site_allowed(args.site, "", [], row["sites"]) == "ok"
            and (entry := credentials.load(row["name"]))
        ]
    except (credentials.CredentialError, KeyringError) as e:
        raise ops.OpError("failed", f"The stored credentials could not be read ({type(e).__name__}).") from None
    if user is not None and any(e.user is not None for _, e in here):
        here = [(n, e) for n, e in here if e.user is not None and e.user.casefold() == user.casefold()]
    if same := next((n for n, e in here if e.password == password), None):
        return {"state": "same", "name": same}
    if len(here) == 1:  # of several, which one changed is not known
        return {"state": "changed", "name": here[0][0]}
    names, base = {row["name"] for row in rows}, _site_name(args.site)
    name = next(n for n in (base, *(f"{base}-{i}" for i in range(2, len(rows) + 3))) if n not in names)
    return {"state": "new", "name": name}


@ops.op("cred.signin", SignIn, wakes=False)
async def cred_signin(db: Db, args: SignIn, caller: ops.Caller) -> dict:
    """Whether a sign-in the owner just made is worth a question. It says only new, changed or same: never a value."""
    return await _signed_in(db, args)


@ops.op("cred.signin_save", SignInSave)
async def cred_signin_save(db: Db, args: SignInSave, caller: ops.Caller) -> dict:
    """The owner's yes: a new credential for that host alone, or the new password of the one it matches."""
    found = await _signed_in(db, args)
    if found["state"] == "new":
        # an unknown one stops it before anything is stored
        agent = await agents.row(db, args.agent) if args.agent else None
        await _cred_write(
            db, Cred(name=found["name"], sites=[args.site], user=args.user, password=args.password), caller, True
        )
        if agent is not None:
            held = agent["permissions"] or {}
            await agents.edit(
                db,
                args.agent or "",
                {"permissions": {**held, "credentials": [*allowed_credentials(agent), found["name"]]}},
            )
    elif found["state"] == "changed":
        await _cred_write(db, Cred(name=found["name"], password=args.password), caller, False)
    return found
