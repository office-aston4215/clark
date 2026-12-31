"""The one table of Clark's processes: what the supervisor keeps running, `clark run` starts (`cli.py`) and Home
lists."""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase

import keyring

from clark.common.config import KEYRING_SERVICE
from clark.common.wsl import DISTRO, keep_alive
from clark.external import tunnel
from clark.external.llm import server_argv, server_exe
from clark.kernel import shared_mcp
from clark.kernel.db import JWT_SECRET, ROLES_ON, TOKEN_ENV, Db, db_role, role_token, signed_with
from clark.kernel.proc import child_python

log = logging.getLogger(__name__)

KEEP_ALIVE = f"wsl:{DISTRO}"


@dataclass(frozen=True)
class Proc:
    """A Python process: `python -m <module>`, its `main(db)` in `<module>.__main__`. `alive` marks one that writes
    the `alive` beat; `when` says whether it is desired right now (read on every call); one with a `setting` (a list) is
    desired only while that is not empty."""

    name: str
    module: str
    alive: bool = False
    when: Callable[[], bool] = lambda: True
    setting: str = ""


FIXED: dict[str, Proc] = {
    p.name: p
    for p in [
        Proc("system", "clark.system", alive=True),  # triggers, notifier, periodic work
        Proc("device-link", "clark.device_link", alive=True),
        Proc("ui-api", "clark.ui_api", alive=True),  # the UI apps' WebSocket (D-EZ): 127.0.0.1:56337
        Proc("memory", "clark.memory", alive=True),  # the worker and the MCP and loopback listeners
        Proc("voice", "clark.voice", alive=True),
        Proc("computer-use", "clark.computer_use", alive=True),  # this computer's own screen (127.0.0.1:56340)
        Proc("browser", "clark.browser", alive=True),  # Clark's own Chrome (127.0.0.1:56339); it opens at its first use
        Proc(
            "mcp-host", "clark.mcp_host", alive=True, setting=shared_mcp.SETTING
        ),  # shared MCP servers (127.0.0.1:56334)
        # The Windows device app (no database: `beats` writes its heartbeat), once this computer is signed in as a
        # device.
        Proc(
            "device", "clark.device", when=lambda: keyring.get_password(KEYRING_SERVICE, "device.session") is not None
        ),
    ]
}


async def _read(db: Db) -> tuple[list[dict], list[Proc]]:
    """The enabled Agents, and the fixed processes that are desired."""
    keys = [p.setting for p in FIXED.values() if p.setting]
    agents, settings = await asyncio.gather(
        db.select("agents", order="slug", enabled=True), db.select("settings", in_={"key": keys})
    )
    on = {r.get("key") for r in settings if r.get("value")}
    return agents, [p for p in FIXED.values() if (not p.setting or p.setting in on) and p.when()]


def bootstrap(local: bool) -> dict[str, list[str]]:
    """Processes that need no database read (the stack may be down until the distro runs). Local mode also holds
    the distro open: WSL stops it when nothing is attached."""
    out = {}
    if local:
        out[KEEP_ALIVE] = keep_alive()
    if (llm := server_argv()) is not None:  # read on every call: a new build is picked up next time
        out["llm"] = llm
    if (tunnel_argv := tunnel.argv()) is not None:  # cloudflared installed and tunnel.token in keyring
        out["tunnel"] = tunnel_argv
    return out


def child_env(name: str) -> dict[str, str] | None:
    """What a child needs in its environment beyond the supervisor's own, read at each start (a secret never sits in
    argv or in the table the supervisor compares)."""
    return tunnel.env() if name == "tunnel" else _db_env(name)


def _db_env(name: str) -> dict[str, str] | None:
    """The process's own database key, when its role is switched on. Without it a process uses the service key."""
    if (role := db_role(name)) is None:
        return None
    on = json.loads(keyring.get_password(KEYRING_SERVICE, ROLES_ON) or "[]")
    if not any(fnmatchcase(name, pattern) for pattern in on):
        return None
    secret = keyring.get_password(KEYRING_SERVICE, JWT_SECRET) or ""
    if not signed_with(keyring.get_password(KEYRING_SERVICE, "service_key") or "", secret):
        # none was made, or the stack was set up again without it: a key signed with it would open nothing
        log.warning("%s: its database role is on, but the stack does not use %s: service key", name, JWT_SECRET)
        return None
    return {TOKEN_ENV: role_token(role, secret)}


async def desired(db: Db, local: bool) -> dict[str, list[str]]:
    agents, fixed = await _read(db)
    python = child_python()[0]
    return {
        **bootstrap(local),
        **{p.name: [python, "-m", p.module] for p in fixed},
        **{f"agent:{a['slug']}": [python, "-m", "clark.agent", "--agent", a["slug"]] for a in agents},
    }


async def names(db: Db, local: bool) -> list[str]:
    """The names in `desired`, for the pages that list them: read on ui-api's loop, so without the llm's argv, whose
    first read probes the hardware (OpenVINO, for a second or more)."""
    agents, fixed = await _read(db)
    return [
        *([KEEP_ALIVE] if local else []),
        *(["llm"] if server_exe() is not None else []),
        *(["tunnel"] if tunnel.argv() is not None else []),
        *(p.name for p in fixed),
        *(f"agent:{a['slug']}" for a in agents),
    ]
