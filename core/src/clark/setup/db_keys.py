"""This computer's own database keys. Off: nothing here runs unless the owner starts it (`python -m clark.setup ...`).

- `own-secret`: the Local stack signs its keys with a secret made here instead of the one the Supabase CLI publishes,
  with which any program on this computer can sign a service key.
- `own-secret-undo`: the CLI's again, and every process on the service key.
- `db-roles`: a JSON list on stdin of the processes that get a key of their own role (`kernel.db.DB_ROLES`);
  `[]` turns it off. It counts from each process's next start.

The secret is in keyring, and in `supabase/.env` of the project in the distro, for root alone: the CLI reads it there
on every start, whoever starts it, and `SUPABASE_AUTH_JWT_SECRET` stands for `[auth] jwt_secret`."""

import asyncio
import contextlib
import json
import secrets
import signal
import subprocess
import sys
from fnmatch import fnmatchcase

import httpx
import keyring
from keyring.errors import PasswordDeleteError

from clark.backup.pause import PauseError, paused
from clark.common.config import KEYRING_SERVICE, Config
from clark.common.wsl import DISTRO, SetupError, exe_cwd, resolve_exe
from clark.external.stack import PROJECT_DIR, in_distro
from clark.kernel.db import DB_ROLES, JWT_SECRET, ROLES_ON, Db, role_token, signed_with
from clark.kernel.live import joined, watch
from clark.setup.run import _local_config, say

ENV_FILE = f"{PROJECT_DIR}/supabase/.env"
REPAIR = "python -m clark.setup own-secret-undo"
WRITE = f"umask 077 && cat > {ENV_FILE}.new && mv {ENV_FILE}.new {ENV_FILE}"


def _run(argv: list[str], what: str, stdin: bytes | None = None) -> None:
    code = subprocess.run(
        resolve_exe(argv),
        check=False,
        cwd=exe_cwd(argv),
        input=stdin,
        stdout=sys.stderr,  # stdout carries only the JSON lines
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,  # the console's Ctrl+C does not reach it either
    ).returncode
    if code != 0:
        raise SetupError(f"{what} failed with exit code {code}.")


def _as_root(script: str) -> list[str]:
    return ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", "sh", "-c", script]


def _start(secret: str | None) -> Config:
    """The stack started with `secret` (None: the CLI's own); what it says it is reached with."""
    if secret:
        line = f"SUPABASE_AUTH_JWT_SECRET={secret}\n".encode()
        _run(_as_root(WRITE), "Writing the secret into the distro", line)  # on stdin: never in an argv
    else:
        _run(_as_root(f"rm -f {ENV_FILE}"), "Removing the secret from the distro")
    _run(in_distro("start"), "Starting the Supabase stack")
    return _local_config(in_distro("status", "-o", "env"), Config.load().auth_url)


async def _check(cfg: Config, secret: str | None) -> None:
    """The stack took the secret, and both REST and Realtime accept the new service key."""
    if secret and not signed_with(cfg.service_key, secret):
        raise SetupError("The Supabase CLI did not take the secret.")
    db = await Db.connect(cfg, "owner")
    try:
        await db.rpc("db_now")
        changes = watch(db, "system_state", None)
        await anext(changes)  # the join, or the safety read when there is none
        if not joined(db):
            raise SetupError("Realtime does not accept the new key.")
        await changes.aclose()  # pyright: ignore[reportAttributeAccessIssue] - an async generator
    finally:
        await db.client.remove_all_channels()


def _change(secret: str | None) -> None:
    """Ctrl+C is ignored meanwhile: it would leave the worker thread starting the stack with a secret nobody kept. A
    process that is killed does leave that; `own-secret-undo` repairs it, as it needs neither the secret nor a key
    that works."""
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        asyncio.run(_changed(secret))
    finally:
        signal.signal(signal.SIGINT, previous)


async def _changed(secret: str | None) -> None:
    before = Config.load()
    if before.mode != "local":
        raise SetupError("Only a Local database has a secret of its own; Hosted has the project's.")
    old = keyring.get_password(KEYRING_SERVICE, JWT_SECRET)
    try:
        async with paused(await Db.connect(before, "owner")):
            say(f"Changing the database secret. If this is cut off before it ends, run: {REPAIR}")
            try:
                cfg = await asyncio.to_thread(_start, secret)
                await _check(cfg, secret)
                cfg.save()
                if secret:
                    keyring.set_password(KEYRING_SERVICE, JWT_SECRET, secret)
                else:
                    for name in (ROLES_ON, JWT_SECRET):
                        with contextlib.suppress(PasswordDeleteError):  # not there
                            keyring.delete_password(KEYRING_SERVICE, name)
            except Exception as e:
                say("It failed; going back to the keys from before.")
                try:
                    (await asyncio.to_thread(_start, old)).save()
                except Exception as back:  # noqa: BLE001 - whatever it is, the owner needs the repair
                    raise SetupError(
                        f"It failed ({e}), and so did going back ({back}). The database and the stored keys may not "
                        f"match; to repair that, run: {REPAIR}"
                    ) from e
                raise SetupError(f"Nothing was changed: {e}") from e
    except PauseError as e:
        raise SetupError(str(e)) from None


def own_secret() -> None:
    _change(secrets.token_urlsafe(48))
    say(f"Stored {KEYRING_SERVICE}/{JWT_SECRET} and {KEYRING_SERVICE}/service_key.")


def own_secret_undo() -> None:
    _change(None)
    say("The stack uses the Supabase CLI's secret again.")


def db_roles() -> None:
    on = json.loads(sys.stdin.read())
    if not isinstance(on, list) or not all(isinstance(p, str) for p in on):
        raise SetupError('Give a JSON list of process names, such as ["mcp-host", "agent:*"].')
    for pattern in on:
        if not pattern.startswith("agent:") and not any(fnmatchcase(name, pattern) for name in DB_ROLES):
            raise SetupError(f"No process with a role of its own is named {pattern}.")
    if on:
        cfg, secret = Config.load(), keyring.get_password(KEYRING_SERVICE, JWT_SECRET)
        if cfg.mode != "local" or not secret or not signed_with(cfg.service_key, secret):
            raise SetupError("Run own-secret first: without it any program can sign a service key.")
        for role in ("clark_agent", *DB_ROLES.values()):
            key = role_token(role, secret)
            headers = {"apikey": key, "Authorization": f"Bearer {key}"}
            answer = httpx.get(f"{cfg.api_url}/rest/v1/heartbeats?select=id&limit=1", headers=headers)
            if answer.status_code != httpx.codes.OK:
                raise SetupError(f"The database does not accept {role} ({answer.status_code}): run migrate first.")
    keyring.set_password(KEYRING_SERVICE, ROLES_ON, json.dumps(on))
    say(f"Stored {KEYRING_SERVICE}/{ROLES_ON}. Restart Clark for it to count.")
