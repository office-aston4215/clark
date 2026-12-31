"""Google accounts (D-AT, D-AI): sign-in from the Connections page and authorized REST calls.

Secrets stay in keyring service clark.core: the Web client as `google.oauth_client` ({client_id, client_secret}) and
each account as `google:<email>` ({refresh_token, scopes}). Access tokens live only in memory. Nothing here logs a
token, a code or a secret; a refused request raises GoogleError with Google's error reason only."""

import asyncio
import base64
import email.message
import email.utils
import functools
import hashlib
import html.parser
import itertools
import json
import logging
import secrets
import shutil
import threading
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote, urlencode

import httpx
import keyring

from clark.common.config import KEYRING_SERVICE, api_host
from clark.common.http_pool import TIMEOUT
from clark.kernel import permissions

log = logging.getLogger(__name__)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar",
    DRIVE_SCOPE,
]
PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
# ui-api, through the tunnel; registered on the Web client
REDIRECT = f"https://{api_host()}/ui/google/callback"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CLIENT_KEY = "google.oauth_client"
REFRESH_MARGIN_SECONDS = 60  # an access token this close to expiry is refreshed before use


GOOGLE_BACKOFF_FIRST_SECONDS = 1  # the wait after a first 429 or 5xx; it doubles per retry
GOOGLE_BACKOFF_MAX_SECONDS = 60
GOOGLE_REPORT_AFTER_SECONDS = 600  # a call retrying this long is reported once (per account, per run of failures)
RATE_LIMIT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")  # the 403s that mean "slow down"
SCOPE_REASONS = ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT")  # the 403s of a token without the scope
GOOGLE_LASTING = "Google has refused calls for {account} for {minutes} minutes ({reason}); Clark keeps retrying."


DOWNLOAD_RESERVE_BYTES = 1024**3  # free space a download leaves on the disk (not a file size limit, D-Z)


_reserve_lock = threading.Lock()
_reserved = 0  # bytes the downloads running now have claimed against the free space


def _reserve(mine: int, total: int, free: int) -> int:
    """Change one download's claim from `mine` to `total` bytes; refused when the claims of all downloads would pass
    `free`. Returns the new claim."""
    global _reserved
    with _reserve_lock:
        if total > mine and _reserved + total - mine > free:
            raise NotEnoughDisk
        _reserved += total - mine
    return total


class NotEnoughDisk(Exception):
    def __init__(self):
        super().__init__("Not enough free disk space to download this file.")


class GoogleError(Exception):
    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class NotConnected(GoogleError):
    pass


class AlreadyConnected(GoogleError):
    def __init__(self, email: str):
        super().__init__("already_connected")
        self.email = email


def _account_key(email: str) -> str:
    return f"google:{email}"


def _client() -> dict:
    value = keyring.get_password(KEYRING_SERVICE, CLIENT_KEY)
    if not value:
        raise GoogleError("no_oauth_client")
    return json.loads(value)


def _refresh_token(email: str) -> str:
    value = keyring.get_password(KEYRING_SERVICE, _account_key(email))
    if not value:
        raise NotConnected("not_connected")
    return json.loads(value)["refresh_token"]


def signed_out(email: str) -> bool:
    """Google's last answer about the sign-in was a refusal: the owner must sign in again. One word for every page."""
    checked = api_for(email).checked
    return bool(checked and checked[1])


def granted_scopes(email: str) -> list[str]:
    """The scopes Google granted at sign-in; an entry from before they were stored has none
    until its next token refresh (`_refresh`)."""
    value = keyring.get_password(KEYRING_SERVICE, _account_key(email))
    return json.loads(value).get("scopes", []) if value else []


def _reason(response: httpx.Response) -> str:
    """Google's error reason: `error` of the OAuth endpoints, else `error.errors[0].reason` or `error.status`."""
    try:
        error = response.json().get("error")
    except ValueError:
        error = None
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        for detail in error.get("details") or []:  # FCM: the specific code (UNREGISTERED) is only here
            if isinstance(detail, dict) and detail.get("errorCode"):
                return detail["errorCode"]
        reasons = [e.get("reason") for e in error.get("errors") or [] if e.get("reason")]
        if reasons or error.get("status"):
            return reasons[0] if reasons else error["status"]
    return response.reason_phrase or f"HTTP {response.status_code}"


def _stale(response: httpx.Response) -> bool:
    """A new access token may help: this one is refused, or it may be from before the owner gave the scope it lacks."""
    if response.status_code != 403:
        return response.status_code == 401
    try:
        error = response.json().get("error")
    except ValueError:
        return False
    said = [*(error.get("errors") or []), *(error.get("details") or [])] if isinstance(error, dict) else []
    return any(isinstance(d, dict) and d.get("reason") in SCOPE_REASONS for d in said)


def _checked(response: httpx.Response) -> dict:
    if not response.is_success:
        raise GoogleError(_reason(response), response.status_code)
    return response.json() if response.status_code != 204 and response.content else {}


@dataclass(frozen=True)
class SignIn:
    """One sign-in under way: the consent URL for the owner's browser, and what checks and finishes its redirect."""

    url: str
    state: str
    verifier: str


def start(pubsub: bool, fcm: bool, account: str | None = None) -> SignIn:
    """Google's consent URL with a fresh `state` and PKCE verifier; the redirect comes to ui-api.
    `account`: the one to offer first."""
    client = _client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)
    url = (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client["client_id"],
                "redirect_uri": REDIRECT,
                "response_type": "code",
                "scope": " ".join(SCOPES + [PUBSUB_SCOPE] * pubsub + [FCM_SCOPE] * fcm),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent select_account",
            }
            | ({"login_hint": account} if account else {})
        )
    )
    return SignIn(url, state, verifier)


def finish(
    sign_in: SignIn,
    query: dict,
    *,
    expect: str | None = None,
    known: Collection[str] = (),
    transport: httpx.BaseTransport | None = None,
) -> str:
    """The redirect's query: a refresh token for the chosen account in keyring. Returns the email. `expect`: the
    account being reconnected, whose spelling is kept; another one is refused and nothing is stored. `known`: the
    accounts that are not added again: this sign-in did not ask for the scopes of their roles."""
    if not secrets.compare_digest(query.get("state", ""), sign_in.state):
        raise GoogleError("state_mismatch")
    if "code" not in query:
        raise GoogleError(query.get("error", "no_code"))
    client = _client()
    with httpx.Client(timeout=TIMEOUT, transport=transport) as http:
        tokens = _checked(
            http.post(
                TOKEN_URL,
                data={
                    "code": query["code"],
                    "client_id": client["client_id"],
                    "client_secret": client["client_secret"],
                    "redirect_uri": REDIRECT,
                    "grant_type": "authorization_code",
                    "code_verifier": sign_in.verifier,
                },
            )
        )
        if not tokens.get("refresh_token"):
            raise GoogleError("no_refresh_token")
        auth = {"Authorization": f"Bearer {tokens['access_token']}"}
        email = _checked(http.get(USERINFO_URL, headers=auth))["email"]
    if expect and email.casefold() != expect.casefold():
        raise GoogleError("another_account")
    if had := next((k for k in known if k.casefold() == email.casefold()), None):
        raise AlreadyConnected(had)
    email = expect or email  # Google may spell it in another case: that would be a second entry
    entry = {"refresh_token": tokens["refresh_token"], "scopes": tokens.get("scope", "").split()}
    keyring.set_password(KEYRING_SERVICE, _account_key(email), json.dumps(entry))
    return email


def path_segment(value: str) -> str:
    """One URL path segment from outside input. ``.`` and ``..`` are refused: httpx removes dot segments, so they
    would send the request to another endpoint (an event id of ``..`` deletes the whole calendar)."""
    if value in ("", ".", ".."):
        raise ValueError(f"{value!r} is not a valid id")
    return quote(value, safe="")


def allowed_accounts(agent_row: dict) -> list[str]:
    """The agent's `permissions.google_accounts` (same reading as every list permission)."""
    return permissions.strings(agent_row, "google_accounts")


async def accounts(db) -> list[str]:
    return await db.setting("google.accounts")


def forget(email: str, *, transport: httpx.BaseTransport | None = None) -> None:
    """Revokes the account's refresh token at Google and deletes its keyring entry."""
    try:
        token = _refresh_token(email)
    except NotConnected:
        return
    with httpx.Client(timeout=TIMEOUT, transport=transport) as http:
        response = http.post(REVOKE_URL, data={"token": token})  # in the body: a query string could be logged
    if not response.is_success and response.status_code != 400:  # 400: the token is already unusable
        raise GoogleError(_reason(response), response.status_code)
    keyring.delete_password(KEYRING_SERVICE, _account_key(email))


def credentials(email: str):
    """google-auth user credentials for the account (Pub/Sub); NotConnected when it was never connected."""
    from google.oauth2.credentials import Credentials

    refresh_token = _refresh_token(email)
    client = _client()
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URL,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
    )


class _HtmlText(html.parser.HTMLParser):
    """The text of an HTML mail part: script and style dropped, a line break at each block element."""

    BLOCKS = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"})

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        self._skip += tag in ("script", "style")
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _part_text(part: dict) -> str:
    data = part.get("body", {}).get("data", "")
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    header = email.message.Message()
    for h in part.get("headers") or []:
        if h["name"].lower() == "content-type":
            header["Content-Type"] = h["value"]
    try:
        return raw.decode(header.get_content_charset() or "utf-8", errors="replace")
    except LookupError:  # a charset Python does not know
        return raw.decode("utf-8", errors="replace")


def mail_body(message: dict) -> str:
    """A Gmail message (format=full) as event text: a title line, the headers, attachment names, then the whole
    text body (text/plain, else text/html turned into text). No truncation."""
    payload = message.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers") or []}
    plain = html_part = None
    attachments = []
    stack = [payload]
    while stack:
        part = stack.pop(0)
        stack[:0] = part.get("parts") or []
        if part.get("filename"):
            attachments.append(part["filename"])
        elif part.get("mimeType") == "text/plain" and plain is None:
            plain = part
        elif part.get("mimeType") == "text/html" and html_part is None:
            html_part = part
    if plain is not None:
        text = _part_text(plain)
    elif html_part is not None:
        parser = _HtmlText()
        parser.feed(_part_text(html_part))
        parser.close()
        text = "".join(parser.parts).strip()
    else:
        text = ""
    lines = [f"New mail from {headers.get('from', '')}: {headers.get('subject', '')}"]
    lines += [
        f"{name}: {headers[name.lower()]}"
        for name in ("From", "To", "Cc", "Date", "Subject")
        if name.lower() in headers
    ]
    if attachments:
        lines.append("Attachments: " + ", ".join(attachments))
    return "\n".join(lines) + "\n\n" + text


class GoogleApi:
    """Authorized REST calls as one account."""

    report: ClassVar[Callable[[str], Awaitable[None]] | None] = None  # set once per process (trigger, executor)

    def __init__(
        self,
        email: str,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        sleep=asyncio.sleep,
        clock=time.time,  # wall time: an HTTP-date Retry-After and the report window; token expiry stays monotonic
    ):
        self.email = email
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._reported = False  # this account's run of failures was already reported
        self.checked: tuple[datetime, str | None] | None = None  # the last refresh that said something: when, why not
        self._token: str | None = None
        self._expires_at = 0.0
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._refreshing = asyncio.Lock()
        self._refreshes = 0  # how many refreshes succeeded: which token a call went out with

    async def _http(self) -> httpx.AsyncClient:
        """One client per account, so connections are reused. Made again on another event loop (`api_for` is a
        process-wide cache and a client's connections belong to the loop that opened them); the old one is closed."""
        loop = asyncio.get_running_loop()
        if self._client is not None and self._loop is not loop:
            old, self._client = self._client, None
            try:
                await old.aclose()  # marks it closed first, then closes its connections
            except RuntimeError:  # they belonged to a loop that has ended: nothing is left to close on it
                log.debug("the old Google client's connections were already gone")
        if self._client is None:
            self._client, self._loop = httpx.AsyncClient(timeout=TIMEOUT, transport=self._transport), loop
            self._refreshing = asyncio.Lock()  # like the client, it belongs to one loop
        return self._client

    async def check(self) -> None:
        """Refreshes the token, which proves the sign-in; `checked` has the result."""
        await self._refresh()

    async def _refresh(self) -> None:
        entry = keyring.get_password(KEYRING_SERVICE, _account_key(self.email))
        try:
            await self._new_token()
        except GoogleError as e:
            # any other failure proves nothing, and neither does one of a sign-in that a reconnect replaced meanwhile
            if (isinstance(e, NotConnected) or e.reason == "invalid_grant") and (
                entry == keyring.get_password(KEYRING_SERVICE, _account_key(self.email))
            ):
                self.checked = (datetime.now(UTC), e.reason)
            raise
        self.checked = (datetime.now(UTC), None)

    async def _new_token(self) -> None:
        refresh_token = _refresh_token(self.email)  # read each time: a reconnect takes effect at the next refresh
        client = _client()
        tokens = _checked(
            await (await self._http()).post(
                TOKEN_URL,
                data={
                    "client_id": client["client_id"],
                    "client_secret": client["client_secret"],
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        )
        self._token = tokens["access_token"]
        self._refreshes += 1
        self._expires_at = time.monotonic() + tokens.get("expires_in", 0)
        entry = json.loads(keyring.get_password(KEYRING_SERVICE, _account_key(self.email)) or "{}")
        if tokens.get("scope") and "scopes" not in entry and entry.get("refresh_token") == refresh_token:
            entry["scopes"] = tokens[
                "scope"
            ].split()  # an account connected before they were stored: Google says them again
            keyring.set_password(KEYRING_SERVICE, _account_key(self.email), json.dumps(entry))

    async def _renew(self, seen: int) -> None:
        """A new access token in place of refresh number `seen`'s; calls that need one at the same time share it."""
        await self._http()  # the lock of this loop
        async with self._refreshing:
            if self._refreshes == seen:
                await self._refresh()

    async def _usable(self) -> int:
        """Refreshes a missing or expiring token; the number of the refresh the next request goes out with."""
        if self._token is None or time.monotonic() > self._expires_at - REFRESH_MARGIN_SECONDS:
            await self._renew(self._refreshes)
        return self._refreshes

    async def fetch(
        self,
        method: str,
        url: str,
        *,
        params=None,
        json=None,
        content: bytes | None = None,
        headers=None,
        idempotent: bool | None = None,
        retry: bool = True,
    ) -> httpx.Response:
        """The response of an authorized call. A 429 and a rate-limit 403 are retried without a count limit (they
        are refused before processing); a 5xx only when the call is idempotent (default: not a POST), since it does
        not prove nothing happened. The wait is `Retry-After`, else 1 s doubling to 60 s. `retry=False` fails at
        once. A 401 and the 403 of a missing scope refresh the token and repeat the call once: that is how a running
        process gets a scope the owner just gave. Any other failure raises GoogleError; a silence timeout raises to
        the caller (D-AV)."""
        if idempotent is None:
            idempotent = method.upper() != "POST"
        started: float | None = None
        for n in itertools.count():
            seen = await self._usable()
            response = await self._send(method, url, params, json, content, headers)
            if _stale(response):
                await self._renew(seen)
                response = await self._send(method, url, params, json, content, headers)
            if response.is_success:
                self._reported = False  # a success ends the run of failures
                return response
            reason = _reason(response)
            code = response.status_code
            if not retry or not (
                code == 429 or (code >= 500 and idempotent) or (code == 403 and reason in RATE_LIMIT_REASONS)
            ):
                raise GoogleError(reason, code)
            now = self._clock()
            started = now if started is None else started
            if not self._reported and now - started >= GOOGLE_REPORT_AFTER_SECONDS:
                self._reported = True
                await self._tell(reason, now - started)
            await self._sleep(self._wait(response, n, now))
        raise AssertionError  # unreachable: count() never ends

    def _wait(self, response: httpx.Response, n: int, now: float) -> float:
        value = response.headers.get("Retry-After")
        if value:
            try:
                if value.strip().isdigit():
                    seconds = float(value)
                else:
                    date = email.utils.parsedate_to_datetime(value)
                    if date.tzinfo is None:  # a date without a zone is UTC
                        date = date.replace(tzinfo=UTC)
                    seconds = max(date.timestamp() - now, 0.0)
                return min(seconds, GOOGLE_BACKOFF_MAX_SECONDS)  # a huge value must not park the call for days
            except (TypeError, ValueError):
                pass  # not a date: the backoff below
        return min(GOOGLE_BACKOFF_FIRST_SECONDS * 2**n, GOOGLE_BACKOFF_MAX_SECONDS)

    async def _tell(self, reason: str, seconds: float) -> None:
        report = type(self).report
        if report is None:
            return
        try:
            await report(GOOGLE_LASTING.format(account=self.email, minutes=int(seconds // 60), reason=reason))
        except Exception:
            log.exception("reporting a lasting Google failure failed")

    async def download(self, url: str, dest: Path, *, params=None) -> None:
        """GET `url` streamed into `dest` in chunks: a large file is never held whole in memory. One token refresh as
        in `fetch`; no 429/5xx retry (ponytail: use `fetch` semantics here if a download is ever rate-limited in
        practice)."""
        for attempt in range(2):
            seen = await self._usable()
            async with (await self._http()).stream(
                "GET", url, params=params, headers={"Authorization": f"Bearer {self._token}"}
            ) as r:
                if not r.is_success:
                    await r.aread()
                    if attempt == 0 and _stale(r):
                        await self._renew(seen)
                        continue
                    raise GoogleError(_reason(r), r.status_code)
                free = shutil.disk_usage(dest.parent).free - DOWNLOAD_RESERVE_BYTES
                mine = 0  # bytes this download has reserved, so a second one cannot spend the same free space
                try:
                    mine = _reserve(mine, int(r.headers.get("Content-Length") or 0), free)
                    written = 0
                    try:
                        with dest.open("wb") as f:
                            async for chunk in r.aiter_bytes():
                                written += len(chunk)
                                if written > mine:  # no (or a wrong) Content-Length: grow as the bytes arrive
                                    mine = _reserve(mine, written, free)
                                f.write(chunk)
                    except NotEnoughDisk:
                        dest.unlink(missing_ok=True)
                        raise
                finally:
                    _reserve(mine, 0, free)  # release
                return

    async def call(self, method: str, url: str, *, params=None, json=None, headers=None, **kwargs) -> dict:
        """`fetch` as JSON: an empty dict for a 204 or an empty body."""
        return _checked(await self.fetch(method, url, params=params, json=json, headers=headers, **kwargs))

    async def _send(self, method, url, params, json, content, headers) -> httpx.Response:
        return await (await self._http()).request(
            method,
            url,
            params=params,
            json=json,
            content=content,
            headers={**(headers or {}), "Authorization": f"Bearer {self._token}"},
        )

    async def pages(self, url: str, params: dict):
        """Every page of a GET list, following `nextPageToken`; the last page carries the list's own tokens."""
        token = None
        while True:
            page = await self.call("GET", url, params={**params, **({"pageToken": token} if token else {})})
            yield page
            token = page.get("nextPageToken")
            if not token:
                return


api_for = functools.cache(GoogleApi)  # one per account in a process: its access token is reused until it expires
