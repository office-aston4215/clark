"""The Cloudflare tunnel (D-AL): a pinned cloudflared under data/runtime/cloudflared/, run by the supervisor as
`tunnel`.

The supervisor starts cloudflared itself (`argv`) with `tunnel.token` from keyring in the child's environment
(`env`, read at each start): never in argv, a file or a log. Any exit is restarted by the supervisor.
"""

from collections.abc import Callable
from pathlib import Path

import keyring

from clark.common.config import KEYRING_SERVICE
from clark.common.runtime import DATA_ROOT
from clark.external.llm import _download, download_pinned

VERSION = "2026.12.0"
ASSET = "cloudflared-windows-amd64.exe"
SHA256 = "d0e5ea55d46d0d28e5b55029f5a960b08751594634eb75e43652aeeb0082bcba"  # GitHub release API, 2026-12-09
URL = f"https://github.com/cloudflare/cloudflared/releases/download/{VERSION}/{ASSET}"
RUNTIME_DIR = DATA_ROOT / "runtime" / "cloudflared"
TOKEN_KEY = "tunnel.token"
METRICS_PORT = 56327  # cloudflared's metrics/diag server; unset, it binds 20241-20245 or a random port


def exe() -> Path | None:
    path = RUNTIME_DIR / f"cloudflared-{VERSION}.exe"
    return path if path.is_file() else None


def install(fetch: Callable[[str, Path], None] = _download) -> Path:
    if (path := exe()) is not None:
        return path
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    part = RUNTIME_DIR / f".{ASSET}.part"
    try:
        download_pinned(URL, part, SHA256, fetch)
        return part.replace(RUNTIME_DIR / f"cloudflared-{VERSION}.exe")
    finally:
        part.unlink(missing_ok=True)


def is_set_up() -> bool:
    """Without the token nothing outside reaches this computer, and `api_host` may still be the default, another's."""
    return bool(keyring.get_password(KEYRING_SERVICE, TOKEN_KEY))


def argv() -> list[str] | None:
    """The supervisor's `tunnel` process: cloudflared itself, once installed and the token is in keyring."""
    path = exe()
    if path is None or not is_set_up():
        return None
    return [str(path), "tunnel", "--no-autoupdate", "--metrics", f"127.0.0.1:{METRICS_PORT}", "run"]


def env() -> dict[str, str]:
    """The token goes to cloudflared in its environment only: never in argv, a file or a log."""
    return {"TUNNEL_TOKEN": keyring.get_password(KEYRING_SERVICE, TOKEN_KEY) or ""}
