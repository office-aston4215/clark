"""Clark's connection settings: non-secret fields in config.json, secrets in keyring."""

import hmac
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import keyring

from clark.common.logs import RUN, RUN_HEADER

KEYRING_SERVICE = "clark.core"
SECRET_FIELDS = ("db_url", "service_key")
LOOPBACK_KEY = "mem.loopback_key"  # Agents and ui-api send it to memory's loopback port (X-Clark-Key)
BACKUP_KEY = "backup.key"  # encrypts the backup files (clark.backup); exported on Settings → Backup (a sealed read)
# Where this install is reached from outside: config.json's `api_host` (the hostname and, for an account that shares it,
# a slash and its ten characters: worker/clark-hub) and `site` (the origin of the consent page and of the Worker's
# `/projects/clark/clark-mem`), else these. The apps' side is `clark.apiHost` in clients/android/gradle.properties.
API_HOST = "clark.aston4215.com"
# ponytail: stored addresses only are read with it; delete it once every device runs a version with the new one
OLD_API_HOST = "clark-api.aston4215.com"
SITE = "https://aston4215.com"
HOST = r"[a-z0-9-]+(\.[a-z0-9-]+)+"
ADDRESS = HOST + r"(/[a-z2-7]{10})?"
PUSH_KEY = "push.key"  # sends this Main PC's pushes through worker/clark-hub (clark.setup.address)
CONTROL_KEY = "control.key"  # controllers send it to computer-use and device-link's /control (X-Clark-Key)


def control_key() -> str | None:
    return keyring.get_password(KEYRING_SERVICE, CONTROL_KEY)  # read per connection: setup may make it later


def control_headers() -> dict[str, str]:
    """What a controller sends: the key, and the run it works for."""
    return {"X-Clark-Key": control_key() or "", RUN_HEADER: RUN.get()()}


def take_run(headers: Mapping[str, str]) -> None:
    """From here on this context's log lines name the run its caller works for. Only for a caller let in."""
    run = headers.get(RUN_HEADER, "")
    RUN.set(lambda: run)


def control_key_ok(headers: Mapping[str, str]) -> bool:
    """The request carries `X-Clark-Key` equal to the keyring's `control.key` (read now); false when none is made. When
    it does, the log lines of what follows name the caller's run."""
    want, got = control_key(), headers.get("X-Clark-Key", "")
    if not want or not hmac.compare_digest(want.encode(), got.encode()):
        return False
    take_run(headers)
    return True


def config_path() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Clark" / "config.json"


@dataclass(frozen=True)
class Config:
    mode: Literal["local", "hosted"]
    api_url: str
    db_url: str = field(repr=False)
    service_key: str = field(repr=False)
    auth_url: str

    @classmethod
    def load(cls) -> "Config":
        if "CLARK_TEST_PROFILE" in os.environ:
            return cls.load_test()
        public = json.loads(config_path().read_text(encoding="utf-8"))
        secrets = {name: keyring.get_password(KEYRING_SERVICE, name) or "" for name in SECRET_FIELDS}
        return cls(mode=public["mode"], api_url=public["api_url"], auth_url=public["auth_url"], **secrets)

    @classmethod
    def load_test(cls) -> "Config":
        """Only the dedicated clark-test stack. Never fall back to installed credentials."""
        try:
            cfg = cls(**json.loads(os.environ["CLARK_TEST_PROFILE"]))
            api, db = urlsplit(cfg.api_url), urlsplit(cfg.db_url)
            valid = (
                cfg.mode == "local"
                and api.scheme == "http"
                and db.scheme == "postgresql"
                and api.hostname == db.hostname == "127.0.0.1"
                and api.port == 56431
                and db.port == 56432
                and api.path in ("", "/")
                and db.path == "/postgres"
                and cfg.auth_url == "http://127.0.0.1:56431/auth/v1"
                and bool(cfg.service_key)
            )
            if valid:
                return cfg
        except (KeyError, TypeError, ValueError):
            pass
        raise ValueError("An isolated test profile is required; use scripts/test_stack.py.")

    def save(self) -> None:
        for name in SECRET_FIELDS:
            keyring.set_password(KEYRING_SERVICE, name, getattr(self, name))
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        public = {"mode": self.mode, "api_url": self.api_url, "auth_url": self.auth_url}
        public |= {k: v for k, v in stored_public().items() if k in ("data_dir", "api_host", "site") and v}
        path.write_text(json.dumps(public, indent=2), encoding="utf-8")


def stored_public() -> dict:
    """Non-secret fields from an earlier setup, or {} on first run."""
    path = config_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def api_host() -> str:
    return _public("api_host", API_HOST, ADDRESS)


def current(url: str) -> str:
    """A stored device-link address, at the Main PC's address of now."""
    return url.replace(f"wss://{OLD_API_HOST}/", f"wss://{API_HOST}/")


def store_api_host(host: str) -> None:
    if not re.fullmatch(ADDRESS, host):
        raise ValueError(f"api_host must look like {API_HOST}")
    config_path().write_text(json.dumps({**stored_public(), "api_host": host}, indent=2), encoding="utf-8")


def site() -> str:
    return _public("site", SITE, f"https://{HOST}")


def _public(name: str, default: str, shape: str) -> str:
    """OAuth redirects, the CORS origin and the resource URL are made of these: a malformed one is an error, never a
    fallback to another host."""
    value = stored_public().get(name) or default
    if not isinstance(value, str) or not re.fullmatch(shape, value):
        raise ValueError(f"config.json: {name} must look like {default}")
    return value
