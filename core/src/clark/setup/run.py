"""The install step of setup (`python -m clark.setup install`, started by the Clark app's setup screens): checks
whether the distro exists, executes the planned steps, stores keys.

The answers come as one JSON object (`Install`); progress goes out as JSON lines (`say`, `step`). Secrets go straight
from the stack (Local) or the answers (Hosted, the Google client) into keyring; they are never
printed, logged or written to config.json.
"""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote, urlparse, urlsplit

import httpx
import keyring
from keyring.errors import KeyringError
from postgrest.exceptions import APIError
from pydantic import BaseModel, ConfigDict, Field

from clark.backup import dump, restore
from clark.backup.crypt import BackupError, new_key_text
from clark.common.config import (
    BACKUP_KEY,
    CONTROL_KEY,
    KEYRING_SERVICE,
    LOOPBACK_KEY,
    Config,
    stored_public,
)
from clark.common.runtime import REPO_ROOT
from clark.common.wsl import DISTRO, SetupError, exe_cwd, keep_alive, resolve_exe
from clark.device.setup import emit
from clark.external import llm, tunnel
from clark.external.stack import LABELS, plan_setup, project_archive
from clark.kernel import compute
from clark.kernel.db import Db
from clark.kernel.keys import KEY_PROVIDERS, KeyStore
from clark.memory import models as memory_models
from clark.voice.models import fetch_voice_files

HINTS = {
    "wsl_install": "If WSL was just installed, restart Windows and run setup again; if --name is not recognized, run "
    "`wsl --update` first.",
}


def say(text: str) -> None:
    """One line of progress for the setup screen."""
    emit(log=text)


def progress(i: int, n: int, label: str) -> None:
    emit(step=label, i=i, n=n)


SMALL_BYTES = 5 << 20  # a smaller file is there at once: no percent


def _download(url: str, path: Path) -> None:
    """`url` into `path`, saying how much of this file is there (the running step's bar)."""
    with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as out:
        total, done, shown = int(response.headers.get("Content-Length") or 0), 0, 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total > SMALL_BYTES and (percent := done * 100 // total) != shown:
                shown = percent
                emit(progress=percent / 100)


class _Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HostedAnswers(_Answers):
    api_url: str  # the data project, https://<ref>.supabase.co
    access_token: str = Field(repr=False)  # Supabase access token (the CLI's link and push); never stored
    db_password: str | None = Field(None, repr=False)  # both: kept when left out, for the project set up before
    service_key: str | None = Field(None, repr=False)


class GoogleClient(_Answers):
    client_id: str = Field(pattern=r"\.apps\.googleusercontent\.com$")
    client_secret: str = Field(min_length=1, repr=False)


class Install(_Answers):
    mode: Literal["local", "hosted"]
    auth_url: str  # the sign-in project, https://<ref>.supabase.co
    hosted: HostedAnswers | None = None
    google_client: GoogleClient | None = None  # kept when left out
    llm_build: str | None = None


def _capture(argv: list[str]) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(resolve_exe(argv), check=False, capture_output=True, cwd=exe_cwd(argv))
    except OSError:
        return None


def _text(raw: bytes) -> str:
    # wsl.exe's own messages are UTF-16LE; commands run inside the distro print UTF-8.
    return raw.decode("utf-16-le" if b"\x00" in raw else "utf-8", errors="replace")


HOLD_SECONDS = 6 * 3600


def hold_distro() -> None:
    """Keeps the distro, and so the stack, up past this process: the model downloads, the sign-in screen and the task
    registration come before the supervisor holds it. Left running on purpose; it ends by itself.
    ponytail: a fixed 6 h; a setup paused longer than that between its screens finds the stack down (run it again)."""
    argv = keep_alive(str(HOLD_SECONDS))
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    for breakaway in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):  # out of the app's job, where the job allows it
        try:
            subprocess.Popen(
                resolve_exe(argv),
                cwd=exe_cwd(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags | breakaway,
            )
            return
        except OSError:
            continue
    raise SetupError("Could not keep the clark-db distro running (wsl.exe did not start).")


def distro_exists() -> bool:
    listed = _capture(["wsl.exe", "-l", "-q"])
    return DISTRO in (_text(listed.stdout).split() if listed and listed.returncode == 0 else [])


def _parse_env(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.isidentifier():
            values[key] = value.strip().strip('"')
    return values


def _local_config(argv: list[str], auth_url: str) -> Config:
    res = _capture(argv)
    if res is None or res.returncode != 0:
        reason = _text(res.stderr).strip() if res else ""  # keys are on stdout only
        raise SetupError(f"Could not read the stack status (supabase status). {reason}")
    return Config("local", *keys_from_status(_text(res.stdout)), auth_url)


def keys_from_status(text: str) -> tuple[str, str, str]:
    """(api_url, db_url, service_key) from `supabase status -o env`. The service_role JWT comes
    first: PostgREST and every supabase-py version accept it; SECRET_KEY (sb_secret_) is the
    fallback. Errors name the variables present, never their values."""
    values = _parse_env(text)
    service_key = values.get("SERVICE_ROLE_KEY") or values.get("SECRET_KEY")
    if not (values.get("API_URL") and values.get("DB_URL") and service_key):
        raise SetupError(
            "The stack status has no API_URL, DB_URL or SERVICE_ROLE_KEY/SECRET_KEY. "
            f"Variables found: {', '.join(sorted(values)) or 'none'}"
        )
    return values["API_URL"], values["DB_URL"], service_key


NEXT_STEPS = "Next: add your keys on Settings → Accounts and keys and set each Agent's model on the Agents page of the Clark app."


async def owner_next_steps(db) -> bool:
    """Whether an Agent that is on has no model, or a keyed provider in use (an Agent's or memory's pair, a voice entry)
    has no usable key (D-DY). An `openai` pair with `base_url` uses its own credential, not the pool."""
    pairs = [a["model"] for a in await db.select("agents", enabled=True)]
    if None in pairs:
        return True
    pairs.append(await db.setting("memory.model"))
    used = {p["provider"] for p in pairs if p and not p.get("base_url")}
    for kind in ("stt", "tts"):
        used |= {e["provider"] for e in await db.setting(f"voice.{kind}")}
    store = KeyStore(db)
    for provider in sorted(used & set(KEY_PROVIDERS)):
        if not await store.ready(provider):
            return True
    return False


async def _owner_next_steps() -> bool:
    return await owner_next_steps(await Db.connect(Config.load(), "owner"))


def run(answers: Install) -> dict:
    """The install, then whether the owner still has keys or models to add (D-DY): what the last line says."""
    _run(answers)
    try:
        next_steps = asyncio.run(_owner_next_steps())
    except (OSError, httpx.HTTPError, APIError) as e:
        raise SetupError(f"Could not read the Agents and keys ({type(e).__name__}).") from None
    return {"next": NEXT_STEPS if next_steps else None}


async def _assign_compute(llm_build: str | None, stored_build: str | None) -> compute.Device:
    """Fills every unset or refused use of setting `compute` (D-CH) and returns the device `llm` runs on."""
    detected = compute.detect()
    db = await Db.connect(Config.load(), "owner")
    current = await db.setting("compute")
    try:
        value = compute.filled(current, detected, stored_build, llm_build)
    except ValueError as e:
        raise SetupError(str(e)) from None
    if value != current:
        await db.update("settings", {"value": value}, key="compute")
    for use, device in value.items():
        was = current.get(use)
        say(f"  {use}: {device}" + (f" (was {was})" if was and was != device else ""))
    return next(d for d in detected if d.id == value["llm"])  # `filled` keeps only detected devices


def _secrets(answers: Install) -> None:
    """The Google OAuth client, when given (D-AT): straight into keyring."""
    try:
        if answers.google_client:
            value = {
                "client_id": answers.google_client.client_id.strip(),
                "client_secret": answers.google_client.client_secret.strip(),
            }
            keyring.set_password(KEYRING_SERVICE, "google.oauth_client", json.dumps(value))
            say(f"Stored {KEYRING_SERVICE}/google.oauth_client.")
    except KeyringError as e:
        raise SetupError(f"The keyring refused a value: {e}") from None


def _hosted(given: HostedAnswers | None, auth_url: str) -> tuple[Config, str, dict[str, str]]:
    """The Hosted project's config, its ref, and the secrets only the Supabase CLI steps get. A password or key left out
    is the stored one of the same project."""
    if given is None:
        raise SetupError("Hosted needs the data project's URL, access token, DB password and service_role key.")
    api_url = given.api_url.strip().rstrip("/")
    host = urlparse(api_url).hostname or ""
    if not host.endswith(".supabase.co"):
        raise SetupError("The data project URL must look like https://<ref>.supabase.co.")
    if api_url == auth_url:
        raise SetupError("The data project must be a new project, different from the sign-in project.")
    stored = Config.load() if stored_public().get("api_url") == api_url else None
    db_password = given.db_password or (unquote(urlsplit(stored.db_url).password or "") if stored else "")
    service_key = given.service_key or (stored.service_key if stored else "")
    if not db_password or not service_key:
        raise SetupError("Hosted needs the project's database password and service_role key: none are stored for it.")
    db_url = f"postgresql://postgres:{quote(db_password, safe='')}@db.{host}:5432/postgres"
    env = {"SUPABASE_ACCESS_TOKEN": given.access_token, "SUPABASE_DB_PASSWORD": db_password}
    return Config("hosted", api_url, db_url, service_key, auth_url), host.split(".")[0], env


def _run(answers: Install) -> None:
    stored = stored_public()  # before this install writes its own
    stored_build = stored.get("llm_build")  # before compute (D-CH); read once to seed compute.llm
    mode = answers.mode
    auth_url = answers.auth_url.strip().rstrip("/")
    if urlparse(auth_url).scheme != "https":
        raise SetupError("The sign-in project URL must be https://<ref>.supabase.co.")
    _secrets(answers)
    hosted, project_ref, secret_env = _hosted(answers.hosted, auth_url) if mode == "hosted" else (None, "", {})
    steps = plan_setup(mode, mode == "local" and distro_exists(), project_ref)
    later: list[tuple[str, Callable[[], None]]] = [
        ("Installing the local model runtime", lambda: _install_runtime(answers.llm_build, stored_build)),
        ("Installing cloudflared", _install_cloudflared),
        ("Downloading and converting the memory models", fetch_memory_models),
        ("Downloading the voice models", lambda: fetch_voice_files(("",), _download)),
        ("Making Clark's own keys", _make_keys),
    ]
    total = len(steps) + len(later)
    for i, step in enumerate(steps, 1):
        progress(i, total, LABELS[step.name])
        if step.name == "stack_start":
            hold_distro()
        if step.name == "migrate" and mode == stored.get("mode") == "local":  # over an earlier install's data
            back_up_first()
        if step.name == "store_keys":
            (hosted or _local_config(step.argv, auth_url)).save()
            continue
        env = {**os.environ, **secret_env} if step.name in ("link", "migrate") else None
        stdin = project_archive() if step.name == "sync_files" else None
        try:  # the child's output goes to stderr: stdout carries only the JSON lines
            code = subprocess.run(
                resolve_exe(step.argv), check=False, cwd=exe_cwd(step.argv), env=env, input=stdin, stdout=sys.stderr
            ).returncode
        except OSError:
            raise SetupError(f"{step.argv[0]} was not found.") from None
        if code != 0:
            hint = HINTS.get(step.name, "")
            raise SetupError(f"Step failed with exit code {code}: {LABELS[step.name]}. {hint}")
    for i, (label, work) in enumerate(later, len(steps) + 1):
        progress(i, total, label)
        work()


def _install_runtime(llm_build: str | None, stored_build: str | None) -> None:
    say("Assigning compute devices to local models...")
    try:
        device = asyncio.run(_assign_compute(llm_build, stored_build))
    except (OSError, httpx.HTTPError, APIError) as e:
        raise SetupError(f"Could not read or write setting compute ({type(e).__name__}).") from None
    say(f"llama.cpp {llm.TAG}, {compute.llm_build(device)}")
    try:
        llm.install_for(device, _download)
    except (ValueError, OSError) as e:
        raise SetupError(f"Could not install the local model runtime: {e}") from None


def _install_cloudflared() -> None:
    say(f"cloudflared {tunnel.VERSION}")
    try:
        tunnel.install(_download)
    except (ValueError, OSError) as e:
        raise SetupError(f"Could not install cloudflared: {e}") from None


def _make_keys() -> None:
    store_loopback_keys()
    store_backup_key()


# The memory models (D-CI): exported from Hugging Face in a throwaway uv environment with the versions bench\uv.lock
# resolved, never in Clark's. folder -> (model, task)
MEMORY_DIR = memory_models.MODELS_DIR
MEMORY_EXPORTS = {
    memory_models.EMBEDDER: ("BAAI/bge-m3", "feature-extraction"),
    memory_models.RERANKER: ("BAAI/bge-reranker-v2-m3", "text-classification"),
}
OPTIMUM_CLI = [
    "uv",
    "run",
    "--no-project",
    "--python",
    "3.12",
    "--with",
    "optimum-intel[openvino]==2.3.0",
    "--with",
    "optimum==2.3.1",
    "--with",
    "openvino==2026.5.0",
    "--with",
    "openvino-tokenizers==2026.5.0.0",
    "--with",
    "nncf==3.5.0",
    "--with",
    "transformers==5.15.1",
    "--with",
    "torch==2.15.0",
    "optimum-cli",
]


PINS_FILE = "clark-pins"  # in each export's folder: the digest of the command that made it (`_pins`)
# The commands of the exports made before they got a PINS_FILE: a folder without one is as good as marked with these.
UNMARKED = {
    "e35e57298587f2ef76a2c52c7dd9f5cb6744390a2591cbdabf2745eea29112e9",
    "0b90bda53f3b75abb6afc51889d2ef13c4be309155d26f58e41521f1b90e0f56",
}


def _pins(export: list[str]) -> str:
    return hashlib.sha256("\n".join(export).encode()).hexdigest()


def _made_with(folder: Path) -> set[str]:
    """The pins the export in `folder` may be of; none when there is no folder."""
    marker = folder / PINS_FILE
    return {marker.read_text(encoding="utf-8")} if marker.is_file() else UNMARKED if folder.is_dir() else set()


def fetch_memory_models() -> None:
    """The memory exports (D-CJ). One made with the present pins is kept; any other goes to <folder>.part first, which
    takes the folder's place only when it is whole: until then the old one stays. Raises SetupError at the first
    failure; running setup again continues from there. No percent: the exporter does not tell one."""
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    for name, (model, task) in MEMORY_EXPORTS.items():
        folder, part, old = (MEMORY_DIR / f"{name}{end}" for end in ("", ".part", ".old"))
        export = [*OPTIMUM_CLI, "export", "openvino", "-m", model, "--task", task, "--weight-format", "int8"]
        try:
            if old.is_dir() and not folder.is_dir():
                old.rename(folder)  # a swap was cut short
            if _pins(export) in _made_with(folder):
                continue
            if not (part / PINS_FILE).is_file() or _pins(export) not in _made_with(part):  # else: whole, not swapped in
                shutil.rmtree(part, ignore_errors=True)
                say(f"  {name}: downloading {model} and exporting it")
                _export([*export, str(part)], model, part)
                (part / PINS_FILE).write_text(_pins(export), encoding="utf-8")
            shutil.rmtree(old, ignore_errors=True)
            if folder.is_dir():
                folder.rename(old)
            part.rename(folder)
        except OSError as e:
            raise SetupError(f"Could not put {name} in place ({e}). Close Clark and run setup again.") from None
        shutil.rmtree(old, ignore_errors=True)


def _export(argv: list[str], model: str, to: Path) -> None:
    try:
        code = subprocess.run(resolve_exe(argv), check=False, cwd=exe_cwd(argv), stdout=sys.stderr).returncode
    except OSError:
        raise SetupError("uv was not found.") from None
    if code != 0:
        raise SetupError(f"Exporting {model} failed with exit code {code}.")
    if not (to / "openvino_model.xml").is_file():
        raise SetupError(f"Exporting {model} left no model.")


def refresh_models() -> None:
    """An update's part of the model step, while Clark is paused: what this version pins otherwise than the last. A
    failure does not fail the update, as the old models still work."""
    if not MEMORY_DIR.is_dir():
        return  # setup has not fetched any here
    try:
        fetch_memory_models()
        fetch_voice_files(("",), _download)
    except (SetupError, OSError) as e:
        say(f"{e} Clark keeps the models it has; Repair in the installer tries again.")


def _going_back(oldest: str, newest: str, database: str) -> str:
    """What to do when an older Clark was installed over the database of a newer one."""
    usable = [b["name"] for b in restore.backups() if oldest <= str(b.get("migration", "9")) <= newest]
    command = f'cd "{REPO_ROOT}"; & "{sys.executable}" -m clark.backup restore {usable[0]}' if usable else ""
    return f"The database is from a newer Clark: it has migration {database}, this version ends at {newest}. " + (
        "To go back, restore the last backup this version can read; everything written after it is lost. In PowerShell, "
        f"then press Run again: {command}"
        if usable
        else "There is no backup this version can read: install the newer Clark again."
    )


def back_up_first() -> None:
    """Before an existing Local database gets migrations: a backup, checked end to end; when it fails, nothing is
    migrated. Without the `Db`, whose calls may need what the migrations bring: so no audit row, and the daily backup
    is what prunes to `backup.keep`. An empty database, or nothing pending: no backup."""
    versions = restore.repo_migrations()
    try:
        if not dump._psql("select to_regclass('supabase_migrations.schema_migrations')").strip():
            return  # an empty database
        applied = dump._psql("select version from supabase_migrations.schema_migrations").split()
    except BackupError as e:
        raise SetupError(f"Could not read which migrations the database has; none was applied. {e}") from None
    if applied and restore.before_squash(max(applied), versions[0]):
        raise SetupError(
            "The database still lists the migrations from before Clark 1.0.0; nothing was changed. Run "
            "scripts\\db-squash-mark.cmd in Clark's repository, then press Run again."
        )
    if max(applied, default="") > versions[-1]:
        hold_distro()  # the restore needs the stack up
        raise SetupError(_going_back(versions[0], versions[-1], max(applied)))
    pending = [v for v in versions if v not in applied]
    if not pending:
        return
    hold_distro()  # reading the whole file back runs nothing in the distro
    path = dump.BACKUP_DIR / dump.backup_name()
    say(f"Backing up the database before migration {pending[0]}...")
    try:
        store_backup_key()
        key = dump.load_key()
        asyncio.run(dump.dump_to(path, key))
        dump.verify(path, key)
    except Exception as e:  # noqa: BLE001 - any: without a checked backup nothing is migrated
        path.unlink(missing_ok=True)  # Settings must not offer a file that failed its check
        raise SetupError(
            f"The backup before the update failed, so no migration was applied ({type(e).__name__}): {e}"
        ) from None
    say(f"The database before this update is in {path}")


def store_loopback_keys() -> None:
    """Makes the loopback keys in keyring when missing (memory's, and `control.key` for `computer-use` and
    device-link's `/control`); an existing key is kept. Only the names are printed, never a value."""
    for name in (LOOPBACK_KEY, CONTROL_KEY):
        if not keyring.get_password(KEYRING_SERVICE, name):
            keyring.set_password(KEYRING_SERVICE, name, secrets.token_urlsafe(32))
            say(f"Stored {KEYRING_SERVICE}/{name}.")


def store_backup_key() -> None:
    """Makes `backup.key` in keyring when missing; an existing key is kept (a new one would orphan every backup made
    with the old). Only the name is printed. Settings → Backup is how the owner keeps a copy elsewhere."""
    if not keyring.get_password(KEYRING_SERVICE, BACKUP_KEY):
        keyring.set_password(KEYRING_SERVICE, BACKUP_KEY, new_key_text())
        say(f"Stored {KEYRING_SERVICE}/{BACKUP_KEY}. Keep a copy elsewhere: Settings → Backup")
