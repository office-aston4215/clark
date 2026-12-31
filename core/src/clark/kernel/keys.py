"""The key pool (D-DY): provider keys in `api_keys`, values in the keyring under `key.<id>`. A value is read at call
time by `with_key` and handed to the call; it is never stored here, logged, or put in an exception."""

import logging
import os
import re
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from clark.common.config import config_path
from clark.common.runtime import DATA_ROOT
from clark.common.text import printable
from clark.kernel import budget
from clark.kernel.db import Db
from clark.kernel.proc import core_error
from clark.kernel.secrets import secret

MODEL_PROVIDERS = ("anthropic", "openai", "google", "local")
KEY_PROVIDERS = ("anthropic", "openai", "google", "elevenlabs", "azure")

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Key:
    """A pool entry. Holds no value; `region` is set for Azure only."""

    id: str
    provider: str
    kind: Literal["api_key", "token"]
    label: str
    region: str | None = None


def secret_name(key_id: str) -> str:
    return f"key.{key_id}"


# Written by key.add/replace (Settings → Accounts and keys) after a finished sign-in. Codex rewrites auth.json on every
# token refresh, so only this stamp's mtime says "a new sign-in".
SIGNED_IN = "clark-signed-in"


def codex_home(key_id: str) -> Path:
    """A key's own CODEX_HOME. A ChatGPT key's value lives there (`auth.json`, which Codex refreshes and rewrites),
    never in the keyring; an API key's folder holds only Clark's config.toml (D-EK). On Windows it sits beside Clark's
    config.json under %LOCALAPPDATA% (NTFS): the data folder may be on exFAT, which has no ACLs to keep auth.json
    owner-only."""
    if os.name == "nt":
        return config_path().parent / "codex" / key_id
    return DATA_ROOT / "codex" / key_id


# Every Codex run of an openai key reads this (D-EK, D-EL): a ChatGPT key's tokens in auth.json (not the OS keyring),
# an API key's in memory only; no AGENTS.md
# (as Claude runs with no setting sources); search off unless a thread opens it; and off, the built-ins that start work
# outside Clark's executor or serve the ChatGPT apps. The shell features are set per thread (codex `_thread_settings`).
CODEX_CONFIG = """\
cli_auth_credentials_store = "{store}"
project_doc_max_bytes = 0
web_search = "disabled"

[features]
apps = false
plugins = false
remote_plugin = false
goals = false
hooks = false
image_generation = false
sleep_tool = false
guardian_approval = false
external_agent_memory_import = false
in_app_browser = false
in_app_local_automation = false
computer_use = false
browser_use = false
browser_use_external = false
browser_use_full_cdp_access = false
"""


def _owner_only(home: Path) -> None:
    """Restricts a new folder to the current user; raises when it cannot."""
    if os.name != "nt":
        home.chmod(0o700)
        return
    system32 = Path(os.path.expandvars("%SystemRoot%")) / "System32"
    out = subprocess.run(
        [system32 / "whoami.exe", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True
    ).stdout
    sid = out.strip().replace('"', "").rpartition(",")[2]  # the OS's answer, not an environment variable
    if not re.fullmatch(r"S-1-[0-9]+(-[0-9]+)+", sid):
        raise OSError("could not read the current user's SID")
    subprocess.run(
        [system32 / "icacls.exe", home, "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
        check=True,
        capture_output=True,
    )


def write_codex_config(home: Path, store: str = "file") -> None:
    """Writes the key folder's config.toml, creating the folder. Rewritten before every start, so a change here
    reaches keys signed in earlier. `store` is where Codex keeps the credential: "file" (a ChatGPT sign-in) or
    "ephemeral" (an API key, handed over at connect)."""
    if not home.exists():
        home.mkdir(parents=True)
        try:
            _owner_only(home)  # a ChatGPT key's auth.json is plaintext here
        except BaseException:
            shutil.rmtree(home, ignore_errors=True)  # an open folder must not outlive the failure
            raise
    (home / "config.toml").write_text(CODEX_CONFIG.format(store=store), encoding="utf-8")


def codex_env(home: Path) -> dict[str, str]:
    """The environment of a Codex child: Clark alone decides the account and endpoint, so every inherited OPENAI_* and
    CODEX_* variable (an API key, a base URL, an access token) is dropped before CODEX_HOME is set to the key's
    folder; so is RUST_LOG, whose trace level could write the apiKey request to app-server.log. The bundle's helper
    programs go on PATH."""
    from codex_cli_bin import bundled_path_dir

    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("OPENAI_", "CODEX_", "RUST_LOG"))}
    env["CODEX_HOME"] = str(home)
    if helpers := bundled_path_dir():
        env["PATH"] = os.pathsep.join(p for p in (str(helpers), env.get("PATH", "")) if p)
    return env


def has_value(key: Key) -> bool:
    """Whether the key can be used: its keyring value, or for a ChatGPT key a signed-in CODEX_HOME."""
    if key.provider == "openai" and key.kind == "token":
        home = codex_home(key.id)  # Codex's tokens and Clark's stamp: either alone is not a finished sign-in
        return (home / "auth.json").is_file() and (home / SIGNED_IN).is_file()
    return secret(secret_name(key.id)) is not None


def parse_pair(text: str) -> dict:
    """`anthropic/claude-opus-4-5` -> `{"provider": "anthropic", "model": "claude-opus-4-5"}`, split at the first
    `/`."""
    provider, slash, model = text.partition("/")
    if not (slash and provider and model):
        raise ValueError(f"'{printable(text, newlines=False)}' is not provider/model, e.g. anthropic/claude-opus-4-5.")
    if provider not in MODEL_PROVIDERS:
        raise ValueError(
            f"unknown model provider '{printable(provider, newlines=False)}'; expected anthropic, openai, google or local."
        )
    return {"provider": provider, "model": model}


class NoKey(Exception):
    def __init__(self, provider: str):
        super().__init__(f"No usable {provider} key; add one on Settings → Accounts and keys in the Clark app.")


class KeyStore:
    def __init__(self, db: Db):
        self.db = db
        self.served: str | None = None  # the key that last answered through this store

    async def usable(self, provider: str) -> list[Key]:
        """The provider's keys that are not broken, in priority order."""
        rows = await self.db.select("api_keys", order="priority", is_null=("broken",), provider=provider)
        return [Key(r["id"], r["provider"], r["kind"], r["label"], r["region"]) for r in rows]

    async def ready(self, provider: str) -> bool:
        """Whether the provider has a usable key with its value (keyring, or a ChatGPT key's signed-in folder)."""
        return any(has_value(k) for k in await self.usable(provider))

    async def mark_broken(self, key: Key, code: str) -> bool:
        """True only for the call that set it; that call tells Core once."""
        if not await self.db.update("api_keys", {"broken": code}, is_null=("broken",), id=key.id):
            return False
        label = printable(key.label, newlines=False)
        await core_error(
            self.db,
            f"{key.provider} key '{label}' was refused ({code}) and is skipped. Sign in again, or remove it and "
            "add a new one, on Settings → Accounts and keys in the Clark app.",
        )
        return True

    async def mark_used(self, key_id: str) -> None:
        """When the key last served a call, for Settings. Never the caller's problem: a failure is logged."""
        self.served = key_id
        try:
            await self.db.upsert("heartbeats", {"kind": "key", "id": key_id, "at": "now"})
        except Exception:  # noqa: BLE001 - only a note
            log.warning("could not note the use of key %s", key_id)

    async def spent(self, key_id: str, provider: str, model: str, usage: budget.TokenCounts) -> None:
        """One report of tokens on an API key, for its budgets (D-FY)."""
        await budget.spent(self.db, key_id, provider, model, usage)

    async def read(self, key_id: str, windows: dict[str, dict]) -> None:
        """What the provider said a subscription used (D-FY)."""
        await budget.read(self.db, key_id, windows)


async def with_key[T](
    store: KeyStore,
    provider: str,
    call: Callable[[Key, str], Awaitable[T]],
    refused: Callable[[Exception], bool],
) -> T:
    """`call(key, value)` with each usable key in order until one works. A refused key is marked broken; a key with
    no keyring value is skipped; any other failure goes on to the next key. NoKey when no key was tried or every key
    tried was refused; when some key failed for another reason, the last failure."""
    last: Exception | None = None  # the last failure that was not a refusal
    for key in await store.usable(provider):
        value = secret(secret_name(key.id))
        if value is None:
            continue
        try:
            answer = await call(key, value)
        except Exception as e:  # noqa: BLE001 - any failure goes on to the next key
            if not refused(e):
                last = e
                continue
            try:
                await store.mark_broken(key, "unauthorized")
            except Exception as marking:  # noqa: BLE001 - a DB failure must not replace the call's outcome
                log.warning("could not mark a %s key broken (%s)", provider, type(marking).__name__)
        else:
            await store.mark_used(key.id)
            return answer
    if last is None:
        raise NoKey(provider)
    raise last
