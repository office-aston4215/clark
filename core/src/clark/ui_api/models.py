"""Settings → Accounts and keys, Local models and Voice (D-FP): the key pool (D-DY; values sealed), local models
and compute (D-CH), the voice lists and turn timings. A key's value arrives sealed to this computer's key, goes to the
keyring and is never returned, logged or audited."""

import asyncio
import base64
import contextlib
import functools
import json
import logging
import math
import re
import shutil
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
import keyring
from keyring.errors import KeyringError, PasswordDeleteError
from postgrest.exceptions import APIError
from pydantic import AwareDatetime, Field

from clark.common.config import KEYRING_SERVICE
from clark.external import llm
from clark.kernel import budget, compute
from clark.kernel.audit import audit
from clark.kernel.db import Db
from clark.kernel.keys import (
    KEY_PROVIDERS,
    SIGNED_IN,
    Key,
    KeyStore,
    NoKey,
    codex_env,
    codex_home,
    has_value,
    secret_name,
    write_codex_config,
)
from clark.kernel.secrets import secret
from clark.memory import models as memory_models
from clark.protocol import seal
from clark.ui_api import ops, views
from clark.ui_api import seal as seal_key
from clark.voice import local_stt, local_tts, providers, tokens

log = logging.getLogger("clark.ui_api")
REGION = re.compile(r"[a-z0-9]+")
NAME = re.compile(r"[A-Za-z0-9._-]+")
STAGES = ("final", "core_signalled", "first_sentence", "first_audio_sent", "first_sound")
SIGNIN_SECONDS = 900  # a device code the owner never enters: the sign-in is dropped then


@dataclass
class SignIn:
    """One device-code sign-in of a key (`codex login --device-auth`)."""

    id: str  # of this attempt: the app follows it, not the key
    until: str
    proc: asyncio.subprocess.Process
    on_done: Callable[[bool], Awaitable[None]]
    state: str = "waiting"  # then done, failed, expired or cancelled
    task: asyncio.Task = field(init=False)  # what finishes it; set as soon as it is made


# key id -> its last sign-in; an ended one stays until the key's next, so the app can read how it ended
_signins: dict[str, SignIn] = {}
replaced: Counter[str] = Counter()  # per provider: ChatGPT sign-ins renewed in place; `catalog.keep` reads again
_detected = functools.cache(compute.detect)  # OpenVINO and nvidia-smi, once: the hardware does not change


class Sealed(ops.Args):
    """A secret field: base64 sealed to the seal key of `welcome`."""

    sealed: str


def opened(value: Sealed) -> str:
    try:
        text = seal_key.opened(value.sealed)
    except seal.Unsealable:
        raise ops.OpError(
            "invalid", "The value is not sealed to this computer's key; reconnect and try again."
        ) from None
    if not text:
        raise ops.OpError("invalid", "The value is empty.")
    return text


# --- the view


def local_models() -> list[dict]:
    if not llm.MODELS_DIR.is_dir():
        return []
    return [{"name": p.stem, "bytes": p.stat().st_size} for p in sorted(llm.MODELS_DIR.glob("*.gguf"))]


def built_in() -> list[dict]:
    """The models setup installs, by what they do (names of `compute.USES`); `bytes` null: not on this computer."""
    out = []
    for use, folder in (
        ("embed", memory_models.MODELS_DIR / memory_models.EMBEDDER),
        ("rerank", memory_models.MODELS_DIR / memory_models.RERANKER),
        ("stt", local_stt.MODELS_DIR / local_stt.WHISPER),
        ("tts", local_stt.MODELS_DIR / local_tts.FOLDER),
    ):
        size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
        out.append({"use": use, "name": folder.name, "bytes": size or None})
    return out


def loaded() -> set[str] | None:
    """Names the running router has loaded now (its `GET /models` status); None when nothing answers."""
    try:
        r = httpx.get(f"http://127.0.0.1:{llm.PORT}/models", timeout=3)
        r.raise_for_status()
        return {m["id"] for m in r.json()["data"] if m["status"]["value"] == "loaded"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


async def _users(db: Db) -> dict[str, list[str]]:
    """Local model -> who runs on it: Agents by slug, and "Memory" (setting `memory.model`; unset, it uses Core's)."""
    out: dict[str, list[str]] = {}
    agents, memory = await asyncio.gather(db.select("agents", order="slug"), db.setting("memory.model"))
    for who, m in [*((a["slug"], a["model"]) for a in agents), ("Memory", memory)]:
        if m and m["provider"] == "local" and not m.get("base_url"):
            out.setdefault(m["model"], []).append(who)
    return out


def _waiting(key_id: str) -> SignIn | None:
    s = _signins.get(key_id)
    return s if s and s.state == "waiting" else None


def _state(r: dict, limits: list[dict]) -> str:
    mine = [x for x in limits if x["credential"] == r["id"]]
    if _waiting(r["id"]):
        return "signing in"
    if r["broken"]:
        return f"broken ({r['broken']})"
    if not has_value(Key(r["id"], r["provider"], r["kind"], r["label"])):
        return "missing value"
    return "limited" if mine else "ok"


HINT_PREFIX = re.compile(r"sk-[a-z]+-|sk-|AIza")


def hint(value: str | None) -> str | None:
    """A key's masked hint as the Settings board shows it (`sk-ant-…a91f`): its vendor prefix and its last four
    characters, never more; None for a value too short to mask."""
    if not value or len(value) < 16:
        return None
    m = HINT_PREFIX.match(value)
    return f"{m.group(0) if m else ''}…{value[-4:]}"


def account(home: Path) -> str | None:
    """The email of a ChatGPT key's signed-in account: a claim of the id_token Codex keeps in auth.json. Only the
    email leaves here."""
    try:
        token = json.loads((home / "auth.json").read_text(encoding="utf-8"))["tokens"]["id_token"]
        part = token.split(".")[1]
        email = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["email"]
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None
    return email if isinstance(email, str) else None


def _hint(r: dict) -> str | None:
    """What the key row shows under its label: the masked value, or a ChatGPT key's account."""
    return account(codex_home(r["id"])) if _chatgpt(r) else hint(secret(secret_name(r["id"])))


def _key(r: dict, limits: list[dict], used: dict[str, str]) -> dict:
    """A key's row as the page shows it, its limits soonest first; reads the keyring, so it runs off the loop."""
    mine = sorted((x for x in limits if x["credential"] == r["id"]), key=lambda x: x["until"])
    return {k: r[k] for k in ("id", "provider", "kind", "label", "priority", "region")} | {
        "state": _state(r, limits),
        "hint": _hint(r),
        "used_at": used.get(r["id"]),
        "limits": [{"model": x["model"], "until": x["until"]} for x in mine],
    }


async def _view(db: Db, args: dict) -> dict:
    rows = sorted(await db.select("api_keys"), key=lambda r: (r["provider"], r["priority"]))
    now = datetime.now(UTC)
    (
        (usage, limits, beats, users),
        (on, detected),
        (current, stt, tts),
    ) = await asyncio.gather(  # in groups: `gather` types six at most
        asyncio.gather(
            budget.view(db, rows, now),
            db.select("model_limits", gt={"until": now.isoformat()}),
            db.select("heartbeats", kind="key"),
            _users(db),
        ),
        asyncio.gather(asyncio.to_thread(loaded), asyncio.to_thread(_detected)),
        asyncio.gather(db.setting("compute"), db.setting("voice.stt"), db.setting("voice.tts")),
    )
    used = {h["id"]: h["at"] for h in beats}  # KeyStore.mark_used
    return {
        "keys": [await asyncio.to_thread(_key, r, limits, used) | {"usage": usage[r["id"]]} for r in rows],
        "sign_ins": [{"id": s.id, "state": s.state, "until": s.until} for s in _signins.values()],
        "runtime": on is not None,
        "models": [
            m | {"loaded": m["name"] in (on or ()), "used_by": users.get(m["name"], [])}
            for m in await asyncio.to_thread(local_models)
        ],
        "built_in": await asyncio.to_thread(built_in),
        "compute": {
            "devices": [{"id": d.id, "name": d.name, "uses": compute.uses_on(d)} for d in detected],
            "uses": sorted(compute.USES),
            "current": current,
            "cpu_instead": {u: why for u, want in current.items() if (why := compute.cpu_instead(u, want, detected))},
        },
        "voice": {"stt": stt, "tts": tts},
    }


# Every minute: limits end and use grows; neither is in Realtime.
views.VIEWS["models"] = views.ViewSpec(
    ("api_keys", "settings", "agents", "key_budgets", "key_windows"), _view, every=60
)


# --- keys


async def _audited(db: Db, caller: ops.Caller, action: str, row: dict) -> None:
    await audit(
        db,
        f"key.{action}",
        row["id"],
        {"provider": row["provider"], "label": row["label"], "kind": row["kind"], "device": caller.device_id},
    )


def _put(key_id: str, value: str) -> None:
    try:
        keyring.set_password(KEYRING_SERVICE, secret_name(key_id), value)
    except KeyringError as e:
        raise ops.OpError("failed", f"The keyring refused the key ({type(e).__name__}); nothing was saved.") from None


def _chatgpt(row: dict) -> bool:
    return row["provider"] == "openai" and row["kind"] == "token"


URL = re.compile(r"https://\S+")
CODE = re.compile(r"\b[A-Z0-9]{4,}-[A-Z0-9]{4,}\b")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


async def _device_auth(row: dict, on_done: Callable[[bool], Awaitable[None]]) -> dict:
    """Starts Codex's device-code sign-in in the key's own CODEX_HOME and answers its URL and code; Codex writes the
    tokens there itself, Clark never sees them. The sign-in finishes in the background: `on_done(ok)` runs then."""
    from codex_cli_bin import bundled_codex_path

    home = codex_home(row["id"])
    write_codex_config(home)
    auth = home / "auth.json"
    before = auth.stat().st_mtime_ns if auth.is_file() else None
    proc = await asyncio.create_subprocess_exec(
        str(bundled_codex_path()),
        "login",
        "--device-auth",
        env=codex_env(home),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    url = code = None
    try:
        async with asyncio.timeout(60):
            while not (url and code) and (line := await proc.stdout.readline()):
                text = ANSI.sub("", line.decode(errors="replace"))
                url = url or (m.group(0).rstrip(".,)") if (m := URL.search(text)) else None)
                code = code or (m.group(0) if (m := CODE.search(text)) else None)
    except TimeoutError:
        pass
    if not (url and code):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise ops.OpError("failed", "Codex did not give a sign-in URL and code; nothing was saved.")

    async def finish() -> None:
        assert proc.stdout is not None  # a pipe, above
        ok, end = False, "failed"
        try:
            async with asyncio.timeout(SIGNIN_SECONDS):
                while await proc.stdout.readline():  # drained, or the pipe fills and Codex blocks
                    pass
                ok = await proc.wait() == 0 and auth.is_file() and auth.stat().st_mtime_ns != before
        except TimeoutError:
            end = "expired"
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if ok:  # a rewrite moves the mtime: sessions reconnect
            (home / SIGNED_IN).write_text(datetime.now(UTC).isoformat(), encoding="utf-8")
        signin.state = "done" if ok else end  # before `on_done`: its write wakes the page, which reads this
        try:
            await on_done(ok)
        except (APIError, httpx.HTTPError, OSError):  # the task has no caller to answer: logged
            signin.state = "failed"
            log.exception("key sign-in %s did not finish cleanly", row["id"])

    until = (datetime.now(UTC) + timedelta(seconds=SIGNIN_SECONDS)).isoformat()
    signin = _signins[row["id"]] = SignIn(str(uuid.uuid4()), until, proc, on_done)
    signin.task = asyncio.create_task(finish())
    return {"id": signin.id, "url": url, "code": code, "until": until}


async def _sign_in(row: dict, on_done: Callable[[bool], Awaitable[None]]) -> dict:
    """A new sign-in for the key. It replaces one that still waits and takes over what its end does, so a key that was
    being added is still dropped when the new one fails too."""
    if old := _waiting(row["id"]):
        _stop(old)
        on_done = old.on_done
    try:
        return await _device_auth(row, on_done)
    except BaseException:
        await on_done(False)
        raise


def _stop(signin: SignIn) -> None:
    """Kills it: it must not write a sign-in into a folder the key no longer has."""
    signin.state = "cancelled"
    signin.task.cancel()
    with contextlib.suppress(ProcessLookupError):
        signin.proc.kill()


@ops.op("key.sign_in_cancel", ops.Id)
async def key_sign_in_cancel(db: Db, args: ops.Id, caller: ops.Caller) -> dict:
    """Answers how the sign-in ended: one that finished first stays finished."""
    signin = next((s for s in _signins.values() if s.id == args.id), None)
    if signin is None:
        raise ops.not_found("Sign-in", args.id)
    if signin.state == "waiting":
        _stop(signin)
        await signin.on_done(False)
    return {"state": signin.state}


class KeyAdd(ops.Args):
    provider: Literal[KEY_PROVIDERS]  # pyright: ignore[reportInvalidTypeForm]
    label: str = Field(min_length=1, max_length=60)
    token: bool = False  # anthropic: a claude setup-token token; openai: a ChatGPT sign-in (no value)
    region: str | None = None  # azure only
    value: Sealed | None = None


@ops.op("key.add", KeyAdd)
async def key_add(db: Db, args: KeyAdd, caller: ops.Caller) -> dict:
    """An added key goes last. A ChatGPT key answers the sign-in's `url` and `code`; its row stays only if the
    owner finishes the sign-in."""
    p = args.provider
    if args.token and p not in ("anthropic", "openai"):
        raise ops.OpError(
            "invalid", "A token is only for anthropic (claude setup-token) and openai (a ChatGPT sign-in)."
        )
    if (p == "azure") != (args.region is not None):
        raise ops.OpError("invalid", "A region is required for azure and refused for other providers.")
    if args.region is not None and not REGION.fullmatch(args.region):
        raise ops.OpError("invalid", "A region is lower-case letters and digits, like koreacentral.")
    chatgpt = p == "openai" and args.token
    if chatgpt != (args.value is None):
        raise ops.OpError("invalid", "A ChatGPT key takes no value; every other key needs one.")
    value = None if args.value is None else opened(args.value)
    if rows := await db.select("api_keys", provider=p, label=args.label):
        if chatgpt and (old := _waiting(rows[0]["id"])):  # its code was lost: a new one
            return await _sign_in(rows[0], old.on_done)
        raise ops.OpError("refused", f"A {p} key '{args.label}' already exists.")
    last = max((r["priority"] for r in await db.select("api_keys", provider=p)), default=0)
    row = await db.insert(
        "api_keys",
        {
            "provider": p,
            "kind": "token" if args.token else "api_key",
            "label": args.label,
            "priority": last + 1,
            "region": args.region,
        },
    )

    async def done(ok: bool) -> None:
        if ok:  # the write wakes the page now, not at its next interval read
            await db.update("api_keys", {"broken": None}, id=row["id"])
            await _audited(db, caller, "add", row)
        else:  # no row without its value
            await db.delete("api_keys", id=row["id"])
            shutil.rmtree(codex_home(row["id"]), ignore_errors=True)

    try:
        if value is None:
            return await _sign_in(row, done)
        _put(row["id"], value)
        await _audited(db, caller, "add", row)
        return {}
    except BaseException:
        await done(False)
        raise


class KeyRef(ops.Args):
    provider: Literal[KEY_PROVIDERS]  # pyright: ignore[reportInvalidTypeForm]
    label: str


async def _row(db: Db, ref: KeyRef) -> dict:
    rows = await db.select("api_keys", provider=ref.provider, label=ref.label)
    if not rows:
        raise ops.not_found(f"The {ref.provider} key", ref.label)
    return rows[0]


class KeyMove(KeyRef):
    position: int = Field(ge=1)  # 1 = first


@ops.op("key.move", KeyMove)
async def key_move(db: Db, args: KeyMove, caller: ops.Caller) -> dict:
    row = await _row(db, args)
    await db.rpc("api_key_move", p_id=row["id"], p_position=args.position)
    await _audited(db, caller, "move", row)
    return {}


@ops.op("key.replace", KeyRef)
async def key_replace(db: Db, args: KeyRef, caller: ops.Caller) -> dict:
    """A new sign-in for a ChatGPT key. Any other key is removed and added again."""
    row = await _row(db, args)
    if not _chatgpt(row):
        raise ops.OpError("refused", "Only a ChatGPT sign-in is renewed. Remove this key and add the new one.")

    async def cleared(ok: bool) -> None:
        if not ok:  # unchanged; the write wakes the page now, not at its next interval read
            await db.update("api_keys", {"broken": row["broken"]}, id=row["id"])
            return
        replaced[row["provider"]] += 1
        await db.update("api_keys", {"broken": None}, id=row["id"])
        await db.delete("model_limits", credential=row["id"])
        await db.delete("key_windows", key_id=row["id"])  # they are the old account's
        await _audited(db, caller, "replace", row)

    return await _sign_in(row, cleared)  # over one whose code the page lost, with a new code


def _sign_out(home: Path) -> None:
    for name in ("auth.json", SIGNED_IN):
        (home / name).unlink(missing_ok=True)


@ops.op("key.rm", KeyRef)
async def key_rm(db: Db, args: KeyRef, caller: ops.Caller) -> dict:
    row = await _row(db, args)
    if signin := _waiting(row["id"]):
        _stop(signin)
    _signins.pop(row["id"], None)
    home = codex_home(row["id"])
    try:  # the sign-in first, so one that cannot be deleted keeps the row
        _sign_out(home)
    except OSError as e:
        raise ops.OpError(
            "failed", f"Could not remove the sign-in in {home} ({type(e).__name__}); the key was kept."
        ) from None
    await db.delete("api_keys", id=row["id"])
    await db.delete("model_limits", credential=row["id"])
    await db.delete("heartbeats", kind="key", id=row["id"])
    if not _chatgpt(row):
        with contextlib.suppress(PasswordDeleteError):  # already gone
            keyring.delete_password(KEYRING_SERVICE, secret_name(row["id"]))
    await _audited(db, caller, "rm", row)
    left = None
    try:  # running chains drop the key on refresh; a live app-server keeps its sqlite files open until then
        shutil.rmtree(home)
    except FileNotFoundError:
        pass
    except OSError:
        with contextlib.suppress(OSError):
            _sign_out(home)
        left = str(home)
    return {"left_behind": left}  # a folder a running Clark holds: deleted once Clark is stopped


# --- local models


def _reload() -> bool:
    """Asks the running router to rescan the folder; False when nothing answers."""
    try:
        httpx.get(f"http://127.0.0.1:{llm.PORT}/models?reload=1", timeout=3).raise_for_status()
    except httpx.HTTPError:
        return False
    return True


def local_path(text: str) -> bool:
    """An absolute path on a local drive: a UNC or device path (\\\\host\\share, \\\\?\\) would make this computer
    reach a network share (and offer its NTLM sign-in) on an app's word."""
    return Path(text).is_absolute() and not text.replace("/", "\\").startswith("\\\\")


def _fetch(source: str, partial: Path) -> None:
    if source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=60) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)  # streamed: a model is gigabytes
            if response.length:  # what is left of Content-Length: a dropped connection reads as the end
                raise OSError(f"the download ended {response.length} bytes early; add it again")
        return
    path = Path(source)
    if not local_path(source):
        raise ops.OpError("invalid", "A model path is a local absolute path on Core's computer (no network share).")
    if not path.is_file():
        raise ops.not_found("File", source)
    shutil.copyfile(path, partial)


class ModelAdd(ops.Args):
    source: str = Field(min_length=1)  # a .gguf path on Core's computer, or an https URL it downloads
    name: str | None = None  # default: the file name without .gguf


@ops.op("model.add", ModelAdd)
async def model_add(db: Db, args: ModelAdd, caller: ops.Caller) -> dict:
    stem = Path(urllib.parse.urlparse(args.source).path if args.source.startswith("https://") else args.source)
    if stem.suffix.lower() != ".gguf":
        raise ops.OpError("invalid", "Only GGUF model files are supported (a file or URL ending in .gguf).")
    if args.source.startswith("http") and not args.source.startswith("https://"):
        raise ops.OpError("invalid", "A model URL must be https.")
    name = (args.name or stem.stem).removesuffix(".gguf")
    if not NAME.fullmatch(name):
        raise ops.OpError("invalid", f"Model name '{name}' may only use A-Z a-z 0-9 . _ - ; give another name.")
    target = llm.MODELS_DIR / f"{name}.gguf"
    if target.exists():
        raise ops.OpError("refused", f"A model named '{name}' already exists.")
    llm.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")  # the router lists only *.gguf files
    try:
        await asyncio.to_thread(_fetch, args.source, partial)
        partial.rename(target)
    except OSError as e:
        raise ops.OpError("failed", f"Could not get the model: {e.strerror or e}") from None
    finally:
        partial.unlink(missing_ok=True)
    return {"name": name, "runtime_running": await asyncio.to_thread(_reload)}


@ops.op("model.rm", ops.Name)
async def model_rm(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    target = llm.MODELS_DIR / f"{args.name}.gguf"
    if not NAME.fullmatch(args.name) or not target.is_file():
        raise ops.not_found("Model", args.name)
    if users := (await _users(db)).get(args.name):
        raise ops.OpError(
            "refused", f"Model '{args.name}' is used by {', '.join(users)}. Choose another model there first."
        )
    try:
        target.unlink()
    except OSError as e:
        raise ops.OpError(
            "refused",
            f"Could not remove model '{args.name}' ({e.strerror or e}); the local runtime may "
            "have it loaded. Try again after it is unloaded.",
        ) from None
    await asyncio.to_thread(_reload)
    return {}


class ComputeSet(ops.Args):
    use: str
    device: str


@ops.op("compute.set", ComputeSet)
async def compute_set(db: Db, args: ComputeSet, caller: ops.Caller) -> dict:
    """For `llm`, the matching llama.cpp build is installed first; the supervisor restarts llm at its next read."""
    detected = await asyncio.to_thread(_detected)
    if (refusal := compute.check(args.use, args.device, detected)) is not None:
        raise ops.OpError("refused", refusal)
    if args.use == "llm":
        device = next(d for d in detected if d.id == args.device)
        try:
            await asyncio.to_thread(llm.install_for, device)
        except (ValueError, OSError) as e:
            raise ops.OpError("failed", f"Could not install the local model runtime: {e}") from None
    await ops.change_setting(db, "compute", lambda now: {**now, args.use: args.device})
    return {}


# --- voice


class VoiceEdit(ops.Args):
    stt: list[dict] | None = None
    tts: list[dict] | None = None


@ops.op("voice.edit", VoiceEdit)
async def voice_edit(db: Db, args: VoiceEdit, caller: ops.Caller) -> dict:
    if args.stt is None and args.tts is None:
        raise ops.OpError("invalid", "Give stt, tts or both.")
    parsed = {}
    for kind in ("stt", "tts"):
        if (value := getattr(args, kind)) is not None:
            try:
                parsed[kind] = providers.parse(value)
            except ValueError as e:
                raise ops.OpError("invalid", f"{kind}: {e}") from None
    for kind, entries in parsed.items():  # written only after both lists passed
        await db.update("settings", {"value": [e.model_dump(exclude_none=True) for e in entries]}, key=f"voice.{kind}")
    return {}


class VoiceVoices(ops.Args):
    provider: Literal["elevenlabs", "azure", "local"]  # Built-in speech has each device's own


@ops.op("voice.voices", VoiceVoices, wakes=False)
async def voice_voices(db: Db, args: VoiceVoices, caller: ops.Caller) -> dict:
    """The voices a provider can speak with, and the one it uses when an entry names none."""
    if args.provider == "local":
        found = providers.LOCAL_VOICES
    else:
        name = {"elevenlabs": "ElevenLabs", "azure": "Azure"}[args.provider]
        try:
            found = await tokens.voices(args.provider, KeyStore(db))
        except NoKey as e:
            raise ops.OpError("refused", str(e)) from None
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            hint = " Check that the key may read voices." if code in (401, 403) else ""
            raise ops.OpError("failed", f"{name} did not give its voices (HTTP {code}).{hint}") from None
        except httpx.HTTPError:
            raise ops.OpError("failed", f"Could not reach {name} for its voices.") from None
    return {
        "voices": [{"id": i, "name": n} for i, n in found.items()],
        "default": providers.DEFAULT_VOICES[args.provider],
    }


def _rank(values: list[int], p: float) -> int:
    """Nearest rank: the sorted value at rank ceil(p * n)."""
    return values[math.ceil(p * len(values)) - 1]


def _stage(values: list[int]) -> dict:
    values = sorted(values)
    return {
        "n": len(values),
        "median": _rank(values, 0.5) if values else None,
        "p90": _rank(values, 0.9) if values else None,
    }


class VoiceStats(ops.Args):
    since: AwareDatetime | None = None
    stt: str | None = None
    tts: str | None = None


@ops.op("voice.stats", VoiceStats, wakes=False)
async def voice_stats(db: Db, args: VoiceStats, caller: ops.Caller) -> dict:
    """Per stage, milliseconds from speech end: count, median and p90 by nearest rank; `used`: when each provider last
    served a turn."""
    eq: dict[str, Any] = {k: v for k, v in (("stt", args.stt), ("tts", args.tts)) if v is not None}
    turns = await db.select(
        "voice_turns", order="id", gt={"created_at": args.since.isoformat()} if args.since else None, **eq
    )
    return {
        "turns": len(turns),
        "used": {
            kind: {t[kind]: t["created_at"] for t in turns if t.get(kind)} for kind in ("stt", "tts")
        },  # oldest first
        "stages": {s: _stage([t["marks"][s] for t in turns if t["marks"].get(s) is not None]) for s in STAGES},
    }
