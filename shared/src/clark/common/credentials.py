"""Credential values for Computer Use and Phone Use (D-CP). A value lives only in keyring `clark.core` as
`cred.<name>`; the `credentials` table holds names and where each may be used. `resolve` is the one reader the
loop calls: the value goes to the device and never into a log, a tool result, a repr or a model input."""

import base64
import contextlib
import hashlib
import hmac
import json
import re
import struct
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qs, unquote, urlparse

import keyring
from keyring.errors import PasswordDeleteError

from clark.common.config import KEYRING_SERVICE

KEY_PREFIX = "cred."
PARTS = ("user", "password", "totp")
DIGITS = "0123456789"
# Every browser whose address bar decides (ruling 18): uia.BROWSERS as image names, and the Android packages. Kotlin's
# `BROWSERS` (Actions.kt) is the same list; test_site_cases_shared compares them.
BROWSERS = (
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "com.android.chrome",
    "com.sec.android.app.sbrowser",
    "org.mozilla.firefox",
    "com.microsoft.emmx",
    "com.brave.browser",
)
DOMAIN = re.compile(r"^([a-z0-9-]+\.)+[a-z0-9-]{2,}$")  # the table's check, applied per element
APP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
HASHES = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


class CredentialError(Exception):
    """A reason in English, safe to show: it never holds a value."""


@dataclass
class Totp:
    secret: str = field(repr=False)
    digits: int = 6
    period: int = 30
    algorithm: str = "SHA1"


@dataclass
class Entry:
    user: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    totp: Totp | None = None

    def parts(self) -> list[str]:
        return [p for p in PARTS if getattr(self, p) is not None]


def dump(entry: Entry) -> str:
    return json.dumps(
        {"v": 1, "user": entry.user, "password": entry.password, "totp": vars(entry.totp) if entry.totp else None}
    )


def parse(value: str) -> Entry:
    try:
        data = json.loads(value)
        if data["v"] != 1:
            raise ValueError
        totp = Totp(**data["totp"]) if data.get("totp") else None
        return Entry(data.get("user"), data.get("password"), totp)
    except (ValueError, KeyError, TypeError):
        raise CredentialError("The stored credential is not in a known format.") from None


def _seed(text: str) -> str:
    seed = re.sub(r"[\s-]", "", text).upper().rstrip("=")
    if not seed:
        raise CredentialError("The TOTP seed is empty.")
    try:
        base64.b32decode(seed + "=" * (-len(seed) % 8))
    except ValueError:
        raise CredentialError("The TOTP seed is not base32.") from None
    return seed


def parse_totp(text: str) -> Totp:
    text = text.strip()
    if not text.lower().startswith("otpauth://"):
        return Totp(_seed(text))
    url = urlparse(text)
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    if url.netloc.lower() != "totp" or "secret" not in q:
        raise CredentialError("The otpauth URI must be otpauth://totp/... with a secret.")
    try:
        digits, period = int(q.get("digits", 6)), int(q.get("period", 30))
    except ValueError:
        raise CredentialError("The otpauth digits and period must be numbers.") from None
    algorithm = unquote(q.get("algorithm", "SHA1")).upper()
    if algorithm not in HASHES or not 1 <= digits <= 10 or period < 1:
        raise CredentialError("The otpauth URI has an unsupported algorithm, digits or period.")
    return Totp(_seed(q["secret"]), digits, period, algorithm)


def totp_code(t: Totp, now: float) -> str:
    key = base64.b32decode(t.secret + "=" * (-len(t.secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", int(now // t.period)), HASHES[t.algorithm]).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**t.digits).zfill(t.digits)


def code_for_typing(t: Totp, now: float, margin_s: float) -> tuple[str, float]:
    """The code to type and the seconds to wait first: with fewer than `margin_s` left in this period the code of the
    next one is returned, so it cannot expire while it is typed."""
    left = t.period - now % t.period
    wait = left if left < margin_s else 0.0
    return totp_code(t, now + wait), wait


def load(name: str) -> Entry | None:
    value = keyring.get_password(KEYRING_SERVICE, KEY_PREFIX + name)
    return parse(value) if value else None


def store(name: str, entry: Entry) -> None:
    keyring.set_password(KEYRING_SERVICE, KEY_PREFIX + name, dump(entry))


def delete(name: str) -> None:
    with contextlib.suppress(PasswordDeleteError):  # already gone
        keyring.delete_password(KEYRING_SERVICE, KEY_PREFIX + name)


def resolve(name: str, part: Literal["user", "password", "totp"], now: float) -> str:
    entry = load(name)
    if entry is None:
        raise CredentialError(f"There is no stored credential '{name}'.")
    if part not in PARTS or getattr(entry, part) is None:
        raise CredentialError(f"Credential '{name}' has no {part}.")
    if part == "totp":
        assert entry.totp is not None  # checked above
        return totp_code(entry.totp, now)
    return getattr(entry, part)


def digits_only(value: str) -> bool:
    """Whether a value can be entered on a number keypad: at least one character and every one an ASCII digit, the
    only ones a 0-9 keypad has a key for. Not `str.isdigit`, which also accepts '²' and other scripts' digits."""
    return bool(value) and all(c in DIGITS for c in value)


def site_allowed(
    host: str | None, app: str, apps: list[str], sites: list[str]
) -> Literal["ok", "wrong_site", "site_unknown"]:
    """In a browser the address bar decides, always (`apps` count only outside browsers)."""
    if app not in BROWSERS and app in apps:
        return "ok"
    if app in BROWSERS and host is None:
        return "site_unknown"
    if host is not None and any(host == s or host.endswith("." + s) for s in sites):
        return "ok"
    return "wrong_site"
