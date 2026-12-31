"""The model lists of the providers, read from the providers themselves (D-FQ): which models the keys can use now, one
list per provider, the union over its keys. Each read is stored, so a provider that does not answer keeps its last list.
No list is written in Clark's code."""

import asyncio
import contextlib
import logging
import re
import tempfile
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

import httpx

from clark.kernel.db import Db
from clark.kernel.keys import Key, KeyStore, NoKey, codex_home, has_value, secret_name
from clark.kernel.secrets import secret
from clark.ui_api import models, ops, views

log = logging.getLogger(__name__)
PROVIDERS = ("anthropic", "openai", "google")
EVERY = 3600  # seconds between two reads of a provider's list
AGAIN = 300  # and after a read that failed
TICK = 10  # how often `keep` looks whether a read is due
READ_SECONDS = 40  # one read, a child process included
NEW = timedelta(days=14)  # how long a model that appeared in a later read counts as new
FIRST = 4  # model lines shown before "older models"
ANTHROPIC = "https://api.anthropic.com/v1/models"
_reading: dict[str, asyncio.Lock] = {p: asyncio.Lock() for p in PROVIDERS}
_alone: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # by key id


class Refused(Exception):
    """The provider refused the key itself."""


def model(id_: str, name: str | None, context: int | None = None, released: str | None = None) -> dict:
    return {"id": id_, "name": name or id_, "context": context or None, "released": released}


def line(id_: str) -> str:
    """The line a model belongs to: its id without versions and dates (`gpt-6.3-astra` and `gpt-6-astra`:
    `gpt-astra`)."""
    return "-".join(p for p in re.split(r"[-_]", id_) if p and not p[0].isdigit())


async def _anthropic(key: Key, value: str) -> tuple[list[dict], bool]:
    if key.kind == "token":
        return await _claude_code(value), False
    async with httpx.AsyncClient(timeout=READ_SECONDS) as http:
        r = await http.get(
            ANTHROPIC, params={"limit": 1000}, headers={"x-api-key": value, "anthropic-version": "2023-06-01"}
        )
    if r.status_code == 401:
        raise Refused("anthropic: 401")
    r.raise_for_status()
    rows = sorted(r.json()["data"], key=lambda m: m.get("created_at") or "", reverse=True)
    return [model(m["id"], m.get("display_name"), m.get("max_input_tokens"), m.get("created_at")) for m in rows], True


@contextlib.asynccontextmanager
async def alone(key_id: str, seconds: float) -> AsyncIterator[None]:
    """One read of a key at a time, so ui-api never has two Codex processes on its folder. The read's `seconds` begin
    when it is its turn, so a wait never makes a healthy key fail."""
    async with _alone[key_id], asyncio.timeout(seconds):
        yield


@contextlib.asynccontextmanager
async def claude_session(token: str, **options) -> AsyncIterator[Any]:
    """The bundled Claude Code on a subscription token alone, in a folder of its own that goes with it."""
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        # An inherited API key or auth token outranks the OAuth token; the CLI reads an empty value as unset.
        env = {
            "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_AUTH_TOKEN": "",
            "CLAUDE_CODE_OAUTH_TOKEN": token,
            "CLAUDE_CONFIG_DIR": folder,
        }
        client = ClaudeSDKClient(ClaudeAgentOptions(cwd=folder, setting_sources=[], env=env, **options))
        try:
            await client.connect()
            yield client
        finally:
            await client.disconnect()


@contextlib.asynccontextmanager
async def codex_rpc(key: Key, value: str) -> AsyncIterator[Any]:
    """Codex's app-server signed in as the key, in the key's folder: open it inside `alone`."""
    from clark.providers.codex import AppServer, Rpc

    home = codex_home(key.id)
    chatgpt = key.kind == "token"
    rpc = Rpc(await AppServer.start(home, str(home.parent), "file" if chatgpt else "ephemeral"))
    try:
        await rpc.request(
            "initialize", {"clientInfo": {"name": "clark", "version": "1"}, "capabilities": {"experimentalApi": True}}
        )
        await rpc.notify("initialized")
        if not chatgpt:
            await rpc.request("account/login/start", {"type": "apiKey", "apiKey": value})
        yield rpc
    finally:
        await rpc.close()


async def _claude_code(token: str) -> list[dict]:
    """A subscription token is for Claude Code alone, so its list is the one the bundled Claude Code offers at start:
    an alias, the model behind it, and a line that begins with its name ("Opus 5.5 · Best for ...")."""
    async with claude_session(token) as client:
        offered = (await client.get_server_info() or {}).get("models") or []
    out: dict[str, dict] = {}
    for m in offered:
        id_ = m.get("resolvedModel") or m["value"]
        out.setdefault(id_, model(id_, "Claude " + (m.get("description") or m["displayName"]).split(" · ")[0]))
    return list(out.values())


async def _openai(key: Key, value: str) -> tuple[list[dict], bool]:
    """Clark runs every OpenAI key through Codex (D-EK), so Codex's list is the one that counts. It is never the whole
    one: Codex answers with its bundled list when it cannot fetch the server's (no network, a revoked sign-in), and an
    update or a hidden model changes it too, so a model missing from it may still exist."""
    rows: list[dict] = []
    cursor = None
    async with codex_rpc(key, value) as rpc:
        while True:
            page = await rpc.request("model/list", {"cursor": cursor} if cursor else {})
            rows += page["data"]
            if not (cursor := page.get("nextCursor")):
                break
    return [
        model(m["model"], (m.get("displayName") or m["model"]).replace("-", " ").replace("GPT ", "GPT-", 1))
        for m in rows
        if not m.get("hidden")
    ], False


async def _google(key: Key, value: str) -> tuple[list[dict], bool]:
    from google import genai
    from google.genai import errors

    from clark.providers.gemini import limit_error

    out = []
    client = genai.Client(api_key=value)
    try:
        async for m in await client.aio.models.list():
            id_ = (m.name or "").removeprefix("models/")
            if (
                "generateContent" in (m.supported_actions or [])
                and id_.startswith("gemini-")
                and not re.search(r"-(tts|image|audio|live|embedding)", id_)
            ):
                out.append(model(id_, m.display_name, m.input_token_limit))
    except errors.APIError as e:
        if (refused := limit_error(e)) and refused.broken:
            raise Refused(f"google: {e.code}") from None
        raise
    finally:
        await client.aio.aclose()
    return out, True


READERS: dict[str, Callable[[Key, str], Awaitable[tuple[list[dict], bool]]]] = {
    "anthropic": _anthropic,
    "openai": _openai,
    "google": _google,
}


def _short(key: Key) -> bool:
    """Whether the key's list is Claude Code's short one (`_claude_code`), read only when no whole list was obtained."""
    return key.provider == "anthropic" and key.kind == "token"


async def _read(db: Db, provider: str) -> tuple[list[dict], bool, bool]:
    """(the union of the usable keys' models, whether a whole list is among them, whether every key read gave a list or
    was refused). Claude Code's short list goes last and is read only when there is no whole one. An empty list is a
    failed read."""
    store = KeyStore(db)
    found: dict[str, dict] = {}
    whole, complete, last = False, True, None
    for key in sorted(await store.usable(provider), key=_short):
        if (whole and _short(key)) or not await asyncio.to_thread(has_value, key):
            continue
        try:
            value = await asyncio.to_thread(secret, secret_name(key.id)) or ""
            async with alone(key.id, READ_SECONDS):
                models_, all_ = await READERS[provider](key, value)
            if not models_:
                raise ValueError("an empty list")
        except Refused as e:
            last = e
            try:
                await store.mark_broken(key, "unauthorized")
            except Exception as marking:  # noqa: BLE001 - a DB failure must not end the read
                log.warning("could not mark a %s key broken (%s)", provider, type(marking).__name__)
        except Exception as e:  # noqa: BLE001 - any failure goes on to the next key; its text may hold the request
            last, complete = e, False
            log.warning("reading %s's model list failed (%s)", provider, type(e).__name__)
        else:
            whole = whole or all_
            for m in models_:
                found.setdefault(m["id"], m)
    if not found:
        raise last or NoKey(provider)
    return list(found.values()), whole, complete


def merged(had: list[dict], now: list[dict], at: str | None) -> list[dict]:
    """The new list, each model with when Clark first saw it; None for the ones of the first list ever read."""
    seen = {m["id"]: m["seen"] for m in had}
    return [m | {"seen": seen.get(m["id"], at if had else None)} for m in now]


async def refresh(db: Db, provider: str) -> bool:
    """Reads the provider's list and stores it. True when every key was read. False when one failed: what the others
    gave is stored, or, when none gave a list, the last list stays, with why."""
    async with _reading[provider]:
        rows = await db.select("model_lists", provider=provider)
        old = rows[0] if rows else {"models": [], "whole": False, "read_at": None}
        at = datetime.now(UTC).isoformat()
        read_now, failure = None, ""
        try:
            read_now = await _read(db, provider)
        except NoKey:
            return False  # nothing to say: the card shows the key's state
        except Exception as e:  # noqa: BLE001 - kept as a name only: its text may hold the request
            failure = type(e).__name__
        # Outside the `except`: a failing write would otherwise carry the provider's exception into the log.
        if read_now is None:
            await db.upsert(
                "model_lists",
                {
                    "provider": provider,
                    "models": old["models"],
                    "whole": old["whole"],
                    "read_at": old["read_at"],
                    "failed_at": at,
                    "error": failure,
                },
            )
            return False
        now, whole, complete = read_now
        # A whole list and one that is not (Claude Code's, Codex's) differ by where they come from: between the two,
        # nothing is new or gone.
        same = old["whole"] == whole
        had = old["models"] if same or not complete else []
        read = {m["id"] for m in now}
        models_ = merged(had, now, at if same else None)
        lost = set()  # only a complete read of the whole list says a model is gone
        read_at = at
        if not complete and had:  # a key that failed may be the one that offers these
            if old["whole"] and not whole:  # a short list adds nothing to a whole one: it could later read as gone
                models_, read_at = had, old["read_at"]  # the list shown is the old one, and so is its date
            else:
                models_ += [m for m in had if m["id"] not in read]
            whole = old["whole"]
        elif complete and whole:
            lost = {m["id"] for m in had}
        # Before the list is stored: if this fails, the next read still has the old list and marks again.
        await _mark_gone(db, provider, lost, read, at)
        await db.upsert(
            "model_lists",
            {
                "provider": provider,
                "models": models_,
                "whole": whole,
                "read_at": read_at,
                "failed_at": None,
                "error": None,
            },
        )
        return complete


async def _mark_gone(db: Db, provider: str, had: set[str], now: set[str], at: str) -> None:
    """An Agent whose model left the list waits until the owner picks another; back in the list, it works again."""
    for a in await db.select("agents", columns="id,model,model_gone"):
        m = a["model"] or {}
        if m.get("provider") != provider or m.get("base_url"):
            continue
        read = {"model->>model": m["model"]}  # only while it is still the model read here: the owner may pick another
        if m["model"] in had - now and not a["model_gone"]:
            # the row change ends its process, which then waits
            await db.update("agents", {"model_gone": at}, id=a["id"], **read)
        elif m["model"] in now and a["model_gone"]:
            await db.update("agents", {"model_gone": None}, id=a["id"], **read)


async def _ready(db: Db, provider: str) -> frozenset[str]:
    keys = await KeyStore(db).usable(provider)
    return frozenset([k.id for k in keys if await asyncio.to_thread(has_value, k)])


async def keep(db: Db) -> None:
    """For the life of ui-api: each provider's list on its own loop, so a slow provider does not hold up another."""
    async with asyncio.TaskGroup() as tg:
        for provider in PROVIDERS:
            tg.create_task(_keep(db, provider))


async def _keep(db: Db, provider: str) -> None:
    """Reads at the start, every EVERY seconds, AGAIN seconds after a read in which a key failed, and when the usable
    keys change (a key added or signed in)."""
    last, due = None, 0.0
    while True:
        try:
            keys = await _ready(db, provider)
            seen = keys, models.replaced[provider]  # a renewed sign-in keeps its key id
            if keys and (seen != last or monotonic() >= due):
                done = await refresh(db, provider)
                last, due = seen, monotonic() + (EVERY if done else AGAIN)
        except Exception as e:  # noqa: BLE001 - name only: the text may hold a request
            log.error("keeping %s's model list failed (%s)", provider, type(e).__name__)
        await asyncio.sleep(TICK)


async def view(db: Db, args: dict) -> dict:
    """Every provider's models as the Model tab shows them, and this PC's (`state`: ok, no_key, refused, not_reached,
    reading, stopped)."""
    now = datetime.now(UTC)
    keys, lists, ends = await asyncio.gather(
        db.select("api_keys", order="priority"), db.select("model_lists"), limit_ends(db)
    )
    stored = {r["provider"]: r for r in lists}
    out = []
    for p in PROVIDERS:
        mine = [k for k in keys if k["provider"] == p]
        good = [
            k
            for k in mine
            if not k["broken"]
            and await asyncio.to_thread(has_value, Key(k["id"], p, k["kind"], k["label"], k["region"]))
        ]
        had = stored.get(p) or {"models": [], "read_at": None, "failed_at": None}
        state = (
            ("refused" if any(k["broken"] for k in mine) else "no_key")
            if not good
            else "not_reached"
            if had["failed_at"]
            else "ok"
            if had["read_at"]
            else "reading"
        )
        out.append(
            {"provider": p, "state": state, "key": _key_words(good[0]) if good else None, "read_at": had["read_at"]}
            | shown(had["models"], now, lambda m, p=p, good=good: free_at(ends, p, m, [k["id"] for k in good]))
        )
    files, on = await asyncio.gather(asyncio.to_thread(models.local_models), asyncio.to_thread(models.loaded))
    out.append(
        {
            "provider": "local",
            "state": "ok" if on is not None else "stopped",
            "key": None,
            "read_at": None,
            "new_since": None,
            "models": [
                {
                    "id": m["name"],
                    "name": m["name"],
                    "context": None,
                    "line": m["name"],
                    "first": True,
                    "new": False,
                    "until": None,
                    "bytes": m["bytes"],
                    "loaded": m["name"] in (on or ()),
                }
                for m in files
            ],
        }
    )
    reads = [r["read_at"] for r in lists if r["read_at"]]
    return {"providers": out, "read_at": max(reads) if reads else None}


def _key_words(k: dict) -> str:
    return "ChatGPT sign-in" if k["provider"] == "openai" and k["kind"] == "token" else f"Key “{k['label']}”"


async def limit_ends(db: Db) -> dict[tuple[str, str, str], str]:
    """(provider, model, key id) -> when that limit ends, of the limits that hold now."""
    rows = await db.select("model_limits", gt={"until": datetime.now(UTC).isoformat()})
    return {(r["provider"], r["model"], r["credential"]): r["until"] for r in rows}


def free_at(ends: dict, provider: str, model_: str, keys: list[str]) -> str | None:
    """When the first of the keys is free again; None while one is."""
    mine = [u for k in keys if (u := ends.get((provider, model_, k)))]
    return min(mine, key=datetime.fromisoformat) if mine and len(mine) == len(keys) else None


def shown(had: list[dict], now: datetime, until: Callable[[str], str | None]) -> dict:
    """The stored list as the card reads it: `first` marks the newest of each line, at most FIRST lines."""
    lines: list[str] = []
    out = []
    for m in had:
        name = line(m["id"])
        first = name not in lines and len(lines) < FIRST
        if name not in lines:
            lines.append(name)
        new = bool(m["seen"]) and now - datetime.fromisoformat(m["seen"]) < NEW
        out.append(
            {k: m[k] for k in ("id", "name", "context")}
            | {"line": name, "first": first or new, "new": new, "until": until(m["id"])}
        )
    return {
        "models": out,
        "new_since": min((m["seen"] for m, o in zip(had, out, strict=True) if o["new"]), default=None),
    }


# limits end; model_limits is not in Realtime
views.VIEWS["catalog"] = views.ViewSpec(("api_keys", "model_lists"), view, every=60)


class Refresh(ops.Args):
    provider: str | None = None  # None: every provider


@ops.op("catalog.refresh", Refresh)
async def catalog_refresh(db: Db, args: Refresh, caller: ops.Caller) -> dict:
    names = [args.provider] if args.provider else list(PROVIDERS)
    if any(p not in PROVIDERS for p in names):
        raise ops.OpError("invalid", f"There is no provider {args.provider!r}.")
    await asyncio.gather(*(refresh(db, p) for p in names))
    return {}
