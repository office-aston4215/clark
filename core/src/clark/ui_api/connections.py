"""The Connections page: Google accounts (D-AT, D-AI) and MCP servers.

Both sign-ins come back through the tunnel to ui-api itself: Google redirects to `/ui/google/callback`, an MCP
server's OAuth to `/ui/mcp/callback` (`callback`, called by the server for those paths). Each carries a one-time
`state` that lives SIGNIN_SECONDS; nothing else on those paths is answered. MCP env values, access tokens
and OAuth client secrets arrive sealed and live only in keyring `clark.core`; the row holds the env values' names, and
the view tells which of the others there is. `OFFERED` is the one list of the services the app offers by name."""

import asyncio
import contextlib
import logging
import os
import re
import subprocess
import time
import tomllib
import winreg
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Literal
from urllib.parse import parse_qs, urlparse

import keyring
from keyring.errors import KeyringError
from mcp.client.stdio import get_default_environment
from mcp.shared.auth import AuthorizationCodeResult
from pydantic import Field

from clark.agent import mcp_client
from clark.common.config import KEYRING_SERVICE, PUSH_KEY
from clark.common.text import printable
from clark.kernel import google
from clark.kernel.db import Db
from clark.kernel.permissions import allowed_mcp, strings
from clark.protocol import ui_views
from clark.ui_api import ops, views
from clark.ui_api.models import Sealed, opened

log = logging.getLogger(__name__)
SIGNIN_SECONDS = 600  # a sign-in's state is good this long
ANSWER_SECONDS = 20  # mcp.test and google.wait hold a call this long before they answer "waiting"
NAME = r"^[a-z0-9][a-z0-9-]{0,19}$"
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

CHECK_SECONDS = 3600  # a Google sign-in whose last evidence is older is checked again while the page is open
SERVICES = {"Gmail": "gmail.modify", "Calendar": "calendar", "Drive": "drive"}  # -> its scope's last part

# The services offered by default, in the order shown (owner's order of 2026-12-29); the app has a logo for each `id`.
# A new address or package version is changed here alone.
OFFERED = (
    ui_views.Service(id="google", name="Google", about="Gmail, Calendar and Drive", sign_in="google"),
    ui_views.Service(
        id="notion",
        name="Notion",
        about="Pages and databases",
        sign_in="oauth",
        http="https://mcp.notion.com/mcp",
    ),
    ui_views.Service(
        id="github",
        name="GitHub",
        about="Repositories, issues and pull requests",
        sign_in="token",
        http="https://api.githubcopilot.com/mcp/",
        key="Personal access token",
        note="Create a personal access token on GitHub. Its permissions limit what Clark can do.",
        link="https://github.com/settings/personal-access-tokens",
    ),
    ui_views.Service(
        id="slack",
        name="Slack",
        about="Channels and messages",
        sign_in="client",
        http="https://mcp.slack.com/mcp",
        note="Requires a Slack app of your own with MCP enabled, internal to your workspace. Add the redirect URL and "
        "the user token scopes in its settings, then enter its client ID and client secret.",
        link="https://api.slack.com/apps",
    ),
    ui_views.Service(
        id="dooray",
        name="Dooray",
        about="Read, search and send web mail",
        sign_in="local",
        folder=r"D:\projects\dooray-mcp",
        note="Runs the dooray-mcp project on the Main PC. It covers Dooray web mail only. You sign in through KAIST SSO "
        "in a browser window there, and the project keeps the session.",
        setup="uv --directory {folder} run dooray-mcp login",
        setup_note="Opens the sign-in window on the Main PC. Run it again when the session expires.",
        login=True,
    ),
    ui_views.Service(
        id="kakaotalk",
        name="KakaoTalk",
        about="Chats through the PC app",
        sign_in="local",
        folder=r"D:\projects\kakaotalk-mcp",
        note="Runs the kakaotalk-mcp project on the Main PC and controls the KakaoTalk PC app, which must be signed in. "
        "Rooms it opens are marked as read. It is unofficial: Kakao may restrict an account that uses automation.",
        setup='uv --directory {folder} run kakaotalk-mcp config --self-name "<profile name>"',
        setup_note="Required once before watching chats. Use your KakaoTalk profile name.",
    ),
)
# id -> the only address an OAuth client's secret for it goes to, whatever its MCP server's metadata says
TOKEN_ENDPOINTS = {"slack": "https://slack.com/api/oauth.v2.user.access"}
# id -> what `uv run` starts in the project's folder; the first word is the project's own name too
LOCAL = {"dooray": ["dooray-mcp"], "kakaotalk": ["kakaotalk-mcp", "mcp"]}


def service_of(row: dict) -> str | None:
    """Which offered service a server is, also one added by hand: by the host of its address, or by the project's
    command, run by `uv` or directly."""
    if row["transport"] == "http":
        host = urlparse(row["url"]).hostname
        return next((s.id for s in OFFERED if s.http and urlparse(s.http).hostname == host), None)
    args, program = row["args"] or [], PureWindowsPath(row["command"] or "").stem.lower()
    if program != "uv":  # the project's own .exe, as in its .venv
        return next((i for i, runs in LOCAL.items() if [program, *args] == runs), None)
    if "run" not in args:
        return None
    return next((i for i, runs in LOCAL.items() if args[-len(runs) :] == runs), None)


def _uv() -> str:
    """The full path of uv.exe: Clark's processes may have started before it was put on the owner's PATH, so that one
    is read too."""
    paths = [os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")]
    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        paths.append(os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]))
    for folder in os.pathsep.join(paths).split(os.pathsep):
        exe = Path(folder.strip('"')) / "uv.exe"
        if exe.is_absolute() and exe.is_file():
            return str(exe)
    raise ops.OpError("refused", "uv.exe was not found on the Main PC. Install uv, then try again.")


def _project(service: str, folder: str) -> str:
    """The folder of a local service's project, checked: what `uv run` starts there is that project and no other."""
    if service not in LOCAL:
        raise ops.OpError("invalid", "Only a service that runs on the Main PC has a project folder.")
    name, path = LOCAL[service][0], Path(os.path.normpath(folder.strip().strip('"')))
    if not re.fullmatch(r"[A-Za-z]:", path.drive) or not path.is_absolute():
        raise ops.OpError("invalid", rf"Give the full path of a folder on the Main PC, such as D:\projects\{name}.")
    if not path.is_dir():
        raise ops.OpError("not_found", f"There is no folder {path} on the Main PC.")
    try:
        project = tomllib.loads((path / "pyproject.toml").read_text(encoding="utf-8")).get("project")
    except (OSError, ValueError):  # none, or not TOML
        project = None
    if not isinstance(project, dict) or project.get("name") != name:
        raise ops.OpError("refused", f"{path} is not the {name} project: its pyproject.toml does not name it.")
    return str(path)


# state -> (expiry, what finishes it). Google: (SignIn, pubsub, fcm, the account reconnected); MCP: the future the
# SDK's callback awaits.
_google: dict[str, tuple[float, tuple[google.SignIn, bool, bool, str | None]]] = {}
_checks: dict[str, asyncio.Task] = {}  # email -> the check running
_mcp: dict[str, tuple[float, asyncio.Future]] = {}
_ended: dict[str, tuple[float, asyncio.Future]] = {}  # state -> (expiry, how it ended: the email, or an OpError)
_listings: dict[str, asyncio.Task] = {}  # server name -> the listing running (it may be waiting for a sign-in)
_urls: dict[str, str] = {}  # server name -> the sign-in URL its listing waits for
_new_url: dict[str, asyncio.Future] = {}  # server name -> its listing's next sign-in URL, until an answer has told it


def _live(pending: dict) -> None:
    for state in [s for s, (until, _) in pending.items() if until < time.monotonic()]:
        del pending[state]


async def _check(email: str) -> None:
    try:
        await google.api_for(email).check()
    except Exception as e:  # noqa: BLE001 - offline, a keyring that is locked: it stays as it was, and is tried again
        log.info("checking a Google sign-in failed: %s", type(e).__name__)
    finally:
        del _checks[email]


async def _account(
    email: str, pubsub: str | None, fcm: str | None, agents: list[dict], triggers: list[dict]
) -> ui_views.GoogleAccount:
    checked = google.api_for(email).checked
    if email not in _checks and (checked is None or (datetime.now(UTC) - checked[0]).total_seconds() > CHECK_SECONDS):
        _checks[email] = asyncio.create_task(_check(email))  # the next read of this view shows its result
    granted = {s.rpartition("/")[2] for s in await asyncio.to_thread(google.granted_scopes, email)}  # a keyring read
    return ui_views.GoogleAccount(
        email=email,
        pubsub=email == pubsub,
        fcm=email == fcm,
        services=[s for s, scope in SERVICES.items() if scope in granted],
        checked_at=checked and checked[0].isoformat(),
        sign_in=google.signed_out(email),
        used_by=[a["slug"] for a in agents if email in strings(a, "google_accounts")],
        triggers=[
            ui_views.AccountTrigger(agent=a["slug"], kind=t["kind"])
            for a in agents
            for t in triggers
            if t["agent_id"] == a["id"] and t["spec"].get("account") == email
        ],
    )


def _tools(pins: dict | None) -> list[ui_views.McpTool]:
    def about(description: str) -> str:
        return next((mcp_client.shown(line.strip()) for line in description.splitlines() if line.strip()), "")

    return [
        ui_views.McpTool(name=mcp_client.shown(n).replace("\n", "\\u{a}"), about=about(p["description"]))
        for n, p in sorted((pins or {}).items())
    ]


def _credential(row: dict) -> Literal["token", "client"] | None:
    if row["transport"] != "http":
        return None
    try:
        return mcp_client.credential(row["name"], row["url"])
    except KeyringError as e:  # locked: the page is still shown
        log.warning("reading the keyring for MCP server %s failed: %s", row["name"], type(e).__name__)
        return None


def _push_key() -> bool:
    try:
        return bool(keyring.get_password(KEYRING_SERVICE, PUSH_KEY))
    except KeyringError as e:  # locked: the page is still shown
        log.warning("reading the push key failed: %s", type(e).__name__)
        return False


async def _view(db: Db, args: dict) -> dict:
    pubsub, fcm, agents, triggers, emails, stored = await asyncio.gather(
        db.setting("google.pubsub"),
        db.setting("fcm"),
        db.select("agents", order="slug"),  # who may use each account and server (permissions)
        db.select("triggers", columns="agent_id,kind,spec"),
        google.accounts(db),
        db.select("mcp_servers", order="name"),
    )
    accounts = [await _account(e, pubsub["account"], fcm["account"], agents, triggers) for e in emails]
    given: list[Literal["token", "client"] | None]  # what each keyring entry says
    given = await asyncio.to_thread(lambda: [_credential(r) for r in stored])
    servers = [
        ui_views.McpServer(
            name=r["name"],
            transport=r["transport"],
            where=r["command"] if r["transport"] == "stdio" else r["url"],
            args=r["args"],
            enabled=r["enabled"],
            env_keys=r["env_keys"],
            pinned=None if r["tool_pins"] is None else len(r["tool_pins"]),
            tools=_tools(r["tool_pins"]),
            testing=r["name"] in _listings,
            used_by=[a["slug"] for a in agents if r["name"] in allowed_mcp(a)],
            service=service_of(r),
            credential=c,
        )
        for r, c in zip(stored, given, strict=True)
    ]
    there = {s.service for s in servers} | ({"google"} if emails else set())
    services = [s.model_copy(update={"added": s.id in there}) for s in OFFERED]
    return ui_views.ConnectionsView(
        google=accounts,
        mcp=servers,
        services=services,
        redirect=mcp_client.MCP_REDIRECT,
        push_ready=not fcm["account"] and await asyncio.to_thread(_push_key),
        pubsub_project=pubsub["project"],
    ).model_dump(mode="json")


views.VIEWS["connections"] = views.ViewSpec(("settings", "mcp_servers"), _view, every=30)  # a check or a listing ended


# --- Google ---


class Connect(ops.Args):
    account: str | None = None  # reconnects this one: what it has is asked for again
    pubsub: bool = False
    fcm: bool = False


@ops.op("google.connect", Connect)
async def google_connect(db: Db, args: Connect, caller: ops.Caller) -> dict:
    await ops.need_tunnel()
    if args.account and args.account not in await google.accounts(db):
        raise ops.not_found("Google account", args.account)
    if args.pubsub and not (await db.setting("google.pubsub"))["project"]:
        raise ops.OpError("invalid", "Enter the Google Cloud project ID first.")
    had = await asyncio.to_thread(google.granted_scopes, args.account) if args.account else []

    async def keeps(key: str, scope: str) -> bool:  # an entry that is gone or has no scopes: its role still needs one
        return bool(args.account) and (scope in had or (await db.setting(key))["account"] == args.account)

    pubsub = args.pubsub or await keeps("google.pubsub", google.PUBSUB_SCOPE)
    fcm = args.fcm or await keeps("fcm", google.FCM_SCOPE)
    try:
        sign_in = google.start(pubsub, fcm, args.account)
    except google.GoogleError as e:
        raise ops.OpError(
            "refused",
            "The Google OAuth client is not in keyring; add it in setup."
            if e.reason == "no_oauth_client"
            else f"Google refused: {e.reason}",
        ) from None
    _live(_google)
    _google[sign_in.state] = (time.monotonic() + SIGNIN_SECONDS, (sign_in, args.pubsub, args.fcm, args.account))
    _live(_ended)
    _ended[sign_in.state] = (time.monotonic() + SIGNIN_SECONDS, asyncio.get_running_loop().create_future())
    return {"url": sign_in.url, "state": sign_in.state}


class PubsubProject(ops.Args):
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")  # Google's form of a project ID


@ops.op("google.pubsub_project", PubsubProject)
async def google_pubsub_project(db: Db, args: PubsubProject, caller: ops.Caller) -> dict:
    """The owner's own Google Cloud project, whose Pub/Sub topic tells of new mail."""
    await ops.change_setting(db, "google.pubsub", lambda now: {**now, "project": args.project})
    return {}


class State(ops.Args):
    state: str


@ops.op("google.wait", State)
async def google_wait(db: Db, args: State, caller: ops.Caller) -> dict:
    """How the sign-in of `google.connect` ended: `{email}`, a refusal in words, or `{waiting}`: ask again. Only the
    caller that started it was told its `state`."""
    _live(_ended)
    if (entry := _ended.get(args.state)) is None:
        raise ops.OpError("refused", "The sign-in was not finished in time.")
    done, _ = await asyncio.wait([entry[1]], timeout=ANSWER_SECONDS)
    if not done:
        return {"waiting": True}
    end = entry[1].result()
    if isinstance(end, ops.OpError):
        raise end
    return {"email": end}


async def _google_done(db: Db, query: dict) -> str:
    _live(_google)
    pending = _google.pop(query.get("state", ""), None)
    if pending is None:
        raise google.GoogleError("state_mismatch")
    if waited := _ended.get(query["state"]):  # the time to come back is over; now the app may ask for the end as long
        _ended[query["state"]] = (time.monotonic() + SIGNIN_SECONDS, waited[1])
    sign_in, pubsub, fcm, account = pending[1]
    known = [] if account else await google.accounts(db)
    email = await asyncio.to_thread(google.finish, sign_in, query, expect=account, known=known)
    google.api_for(email).checked = (datetime.now(UTC), None)  # Google just gave its tokens: that is the evidence
    await ops.change_setting(db, "google.accounts", lambda now: now if email in now else [*now, email])
    for key, wanted in (("google.pubsub", pubsub), ("fcm", fcm)):
        if wanted:
            await ops.change_setting(db, key, lambda now: {**now, "account": email})
    return email


class Email(ops.Args):
    email: str


@ops.op("google.rm", Email)
async def google_rm(db: Db, args: Email, caller: ops.Caller) -> dict:
    if args.email not in await google.accounts(db):
        raise ops.not_found("Google account", args.email)
    users = [t for t in await db.select("triggers") if t["spec"].get("account") == args.email]
    if users:
        slugs = await ops.agent_slugs(db)
        names = ", ".join(sorted({slugs.get(t["agent_id"]) or t["agent_id"] for t in users}))
        raise ops.OpError(
            "refused", f"{args.email} is used by triggers of Agent(s): {names}. Remove those triggers first."
        )
    try:
        await asyncio.to_thread(google.forget, args.email)
    except google.GoogleError as e:
        raise ops.OpError("failed", f"Google did not revoke the sign-in: {e.reason}") from None
    await ops.change_setting(db, "google.accounts", lambda now: [a for a in now if a != args.email])
    for key in ("google.pubsub", "fcm"):
        await ops.change_setting(db, key, lambda now: {**now, "account": None} if now["account"] == args.email else now)
    return {}


# --- MCP servers ---


class SignIn(ops.Args):
    """What the owner gives to sign in to an HTTP server with: an access token, or their own OAuth client."""

    token: Sealed | None = None
    client_id: str | None = Field(None, pattern=r"^[\x21-\x7e]{1,500}$")
    client_secret: Sealed | None = None


class Server(ops.Args):
    name: str = Field(pattern=NAME)
    stdio: str | None = None  # the command
    args: list[str] | None = None  # with stdio
    http: str | None = None  # the URL
    service: str | None = None  # with `folder`: a local service of `OFFERED`, in place of its command
    folder: str | None = Field(None, max_length=1000)
    # the whole set, values sealed; null keeps a stored value; absent: unchanged
    env: dict[str, Sealed | None] | None = None
    enabled: bool | None = None  # edit only
    sign_in: SignIn | None = None  # with an address; null forgets it and the sign-in; absent: unchanged


def _columns(args: Server) -> dict:
    if args.stdio and args.http:
        raise ops.OpError("invalid", "Give a command or a URL, not both.")
    if args.http and args.args is not None:
        raise ops.OpError("invalid", "Arguments go with a command.")
    out: dict = {}
    if bool(args.service) != bool(args.folder) or (args.service and (args.stdio or args.http or args.args)):
        raise ops.OpError("invalid", "Give a service with its project folder, a command, or a URL.")
    if args.service and args.folder:
        runs = ["--directory", _project(args.service, args.folder), "run", "--quiet", *LOCAL[args.service]]
        return {"transport": "stdio", "command": _uv(), "url": None, "args": runs}
    if args.stdio:
        out |= {"transport": "stdio", "command": args.stdio, "url": None}
    if args.http:
        where = urlparse(args.http)
        if where.scheme not in ("http", "https"):
            raise ops.OpError("invalid", "The URL is http:// or https://.")
        # A remote server over http:// cannot work: its sign-in and tokens would travel in the clear, and such a server
        # redirects to https, which the connector does not follow. The owner changes the address, Clark does not.
        if where.scheme == "http" and where.hostname not in mcp_client.LOCAL_HOSTS:
            raise ops.OpError(
                "invalid",
                f"Use https:// for {where.hostname}: over http:// the sign-in and its tokens "
                "would travel in the clear. Only a server on this machine may use http://.",
            )
        out |= {"transport": "http", "url": args.http, "command": None, "args": []}
    if args.args is not None:
        out["args"] = args.args
    return out


def _put_env(name: str, env: dict[str, Sealed | None], stored: list[str]) -> None:
    if bad := [k for k in env if not ENV_KEY.fullmatch(k)]:
        raise ops.OpError(
            "invalid",
            f"'{bad[0].split('=')[0]}' is not a key name: use letters, digits and _, and do not start with a digit.",
        )
    if empty := [k for k, v in env.items() if v is None and k not in stored]:
        raise ops.OpError("invalid", f"Give a value for {empty[0]}.")
    values = {k: opened(v) for k, v in env.items() if v is not None}  # every one opens before any is stored
    try:
        for key, value in values.items():
            keyring.set_password(KEYRING_SERVICE, mcp_client.env_key(name, key), value)
    except KeyringError as e:
        raise ops.OpError("failed", f"The keyring refused a value: {e}") from None


def _opened_sign_in(given: SignIn) -> tuple[str, ...]:
    """(token,) or (client id, client secret), opened and fit for a header or a form."""
    if bool(given.token) == bool(given.client_id or given.client_secret):
        raise ops.OpError("invalid", "Give an access token, or a client ID with its client secret.")
    if given.token:
        out, what = (opened(given.token).strip(),), "access token"
    elif given.client_id and given.client_secret:
        out, what = (given.client_id, opened(given.client_secret).strip()), "client secret"
    else:
        raise ops.OpError("invalid", "Give both the client ID and the client secret.")
    if not re.fullmatch(r"[\x21-\x7e]+", out[-1]):  # never quoted: it is the secret
        raise ops.OpError("invalid", f"The {what} has a space or a character that such a value cannot have.")
    return out


def _put_sign_in(name: str, url: str, values: tuple[str, ...]) -> None:
    try:
        if len(values) == 1:
            mcp_client.put_token(name, url, *values)
        else:
            endpoint = TOKEN_ENDPOINTS.get(service_of({"transport": "http", "url": url}) or "")
            client_id, client_secret = values
            mcp_client.put_client(name, url, client_id, client_secret, endpoint)
    except KeyringError as e:
        raise ops.OpError("failed", f"The keyring refused a value: {type(e).__name__}") from None


async def _row(db: Db, name: str) -> dict:
    rows = await db.select("mcp_servers", name=name)
    if not rows:
        raise ops.not_found("MCP server", name)
    return rows[0]


@ops.op("mcp.add", Server)
async def mcp_add(db: Db, args: Server, caller: ops.Caller) -> dict:
    if not (args.stdio or args.http or args.service):
        raise ops.OpError("invalid", "Give a command or a URL.")
    if await db.select("mcp_servers", name=args.name):
        raise ops.OpError("refused", f"MCP server '{args.name}' already exists.")
    if args.sign_in and not args.http:
        raise ops.OpError("invalid", "An access token or an OAuth client goes with a URL.")
    keys, columns = sorted(args.env or {}), _columns(args)
    values = _opened_sign_in(args.sign_in) if args.sign_in else None
    try:
        _put_env(args.name, args.env or {}, [])
        if values:
            _put_sign_in(args.name, args.http or "", values)
        await db.insert("mcp_servers", {"name": args.name, "env_keys": keys, "tool_pins": {}, **columns})  # D-EM
    except BaseException:
        with contextlib.suppress(KeyringError):  # the first failure is the one to tell
            mcp_client.forget(args.name, keys)  # no row, no secret left behind
        raise
    return {}


def _stop_listing(name: str) -> None:
    """Ends the listing of a definition that is gone; the next test starts a new one."""
    _urls.pop(name, None)
    _new_url.pop(name, None)
    if task := _listings.pop(name, None):
        task.cancel()


@ops.op("mcp.edit", Server)
async def mcp_edit(db: Db, args: Server, caller: ops.Caller) -> dict:
    row = await _row(db, args.name)
    values = _columns(args)
    if args.enabled is not None:
        values["enabled"] = args.enabled
    url = values.get("url", row["url"])
    changes_sign_in = "sign_in" in args.model_fields_set
    if args.sign_in and not url:
        raise ops.OpError("invalid", "An access token or an OAuth client goes with a URL.")
    sign_in = _opened_sign_in(args.sign_in) if args.sign_in else None
    if changes_sign_in:  # written also when only the keyring changes: running Agents read the row's change
        values["env_keys"] = row["env_keys"]
    if args.env is not None:
        _put_env(args.name, args.env, row["env_keys"])
        # written also when only a value changed: running Agents read the row's change
        values["env_keys"] = sorted(args.env)
    if not values:
        raise ops.OpError("invalid", "Nothing to change.")
    _stop_listing(args.name)  # first: it could still store the old address's tokens
    if row["url"] and (url != row["url"] or changes_sign_in):
        mcp_client.forget_sign_in(args.name)  # before the row changes: one address's tokens never go to another
    if sign_in:
        _put_sign_in(args.name, url, sign_in)
    await db.update("mcp_servers", values, id=row["id"])
    _stop_listing(args.name)  # one started meanwhile read the old row
    dropped = set(row["env_keys"]) - set(values.get("env_keys", row["env_keys"]))
    try:
        mcp_client.forget_env(args.name, dropped)
    except KeyringError as e:  # the edit is saved: a value left in the keyring does not make it failed
        log.warning(
            "removing %s of MCP server %s from the keyring failed: %s", sorted(dropped), args.name, type(e).__name__
        )
    return {}


@ops.op("mcp.rm", ops.Name)
async def mcp_rm(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    row = await _row(db, args.name)
    await db.delete("mcp_servers", id=row["id"])
    _stop_listing(args.name)  # before the keyring is emptied: it could still store a sign-in
    mcp_client.forget(args.name, row["env_keys"])
    return {}


async def _listing(row: dict, on_url) -> list:
    """Every tool the server lists now, signing in first when an HTTP server asks: `on_url` gets the sign-in URL."""

    sign_in: dict = {}  # the state of this listing's sign-in, between the SDK's redirect and its callback

    async def redirect(url: str) -> None:
        _live(_mcp)
        sign_in["state"] = (parse_qs(urlparse(url).query).get("state") or [""])[0]
        _mcp[sign_in["state"]] = (time.monotonic() + SIGNIN_SECONDS, asyncio.get_running_loop().create_future())
        on_url(url)

    async def callback() -> AuthorizationCodeResult:
        try:
            return await asyncio.wait_for(_mcp[sign_in["state"]][1], SIGNIN_SECONDS)
        except TimeoutError:
            raise ops.OpError("refused", "The sign-in was not finished in time.") from None
        finally:
            _mcp.pop(sign_in["state"], None)

    async with contextlib.AsyncExitStack() as stack:
        http = row["transport"] == "http"
        client = await mcp_client.connect(stack, row, None, redirect if http else None, callback if http else None)
        tools, cursor = [], None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools += page.tools
            if not (cursor := page.next_cursor):
                return tools


async def _listed(row: dict, signing: bool = False) -> dict:
    """The listing, or the sign-in URL when the server asks the owner to sign in first; `signing`: the owner has that
    URL open, so this waits for the listing behind it, or for another URL that no answer has told yet."""
    name, future = row["name"], asyncio.get_running_loop().create_future
    task = _listings.get(name)
    if task is None:

        def asked(u: str) -> None:
            if _listings.get(name) is not task:  # it was stopped and is still ending
                return
            _urls[name] = u
            if _new_url[name].done():  # one that nobody asked for in time
                _new_url[name] = future()
            _new_url[name].set_result(u)

        def ended(t: asyncio.Task) -> None:
            if not t.cancelled():
                t.exception()  # read, or asyncio logs it whole when nobody waits any more
            if _listings.get(name) is t:
                _stop_listing(name)

        _new_url[name] = future()
        task = _listings[name] = asyncio.create_task(_listing(row, asked))
        task.add_done_callback(ended)
    elif name in _urls and not signing and not _new_url[name].done():
        return {"sign_in": _urls[name]}
    url = _new_url[name]
    done, _ = await asyncio.wait([task, url], timeout=ANSWER_SECONDS, return_when=asyncio.FIRST_COMPLETED)
    if url in done:
        if _new_url.get(name) is url:
            _new_url[name] = future()  # told: the next one is another
        return {"sign_in": url.result()}
    if task not in done:
        return {"waiting": True}
    try:
        return {"tools": task.result()}
    except asyncio.CancelledError:
        raise ops.OpError("failed", f"The test of '{row['name']}' was stopped.") from None
    except Exception as e:  # noqa: BLE001 - the owner reads why
        if isinstance(end := mcp_client.cause(e), ops.OpError):  # the sign-in's own words
            raise end from None
        raise ops.OpError("failed", f"MCP server '{row['name']}' did not answer: {mcp_client.why(e)}") from None


class Test(ops.Name):
    signing: bool = False  # the owner is at the sign-in page: wait for the listing behind it


@ops.op("mcp.test", Test)
async def mcp_test(db: Db, args: Test, caller: ops.Caller) -> dict:
    """The tools the server lists now against their pins. `definition`: all of it as lines; `was`, for a changed tool:
    the pinned lines, or the pinned description as text when the pin is from before the lines were kept. `read_only` and
    `destructive`: the hints the server gives of itself, null when it gives none. Every text of
    the server's but `name` is `shown`: the owner accepts what they see."""
    row = await _row(db, args.name)
    out = await _listed(row, args.signing)
    if "sign_in" in out:
        await ops.need_tunnel()
    if "tools" not in out:
        return out
    pins = row["tool_pins"]
    tools = []
    for tool in out["tools"]:
        pin = (pins or {}).get(tool.name)
        changed = mcp_client.drift(pin, tool) if pin else []
        state = "new" if pin is None else "changed" if changed else "pinned"
        was = pin.get("definition") or mcp_client.shown(pin["description"]) if pin and changed else None
        tools.append(
            {
                "name": tool.name,
                "state": state,
                "hash": mcp_client.tool_hash(tool),
                "changed": changed,
                "now": mcp_client.shown(tool.description or ""),
                "definition": mcp_client.definition(tool),
                "was": was,
                "read_only": tool.annotations.read_only_hint if tool.annotations else None,
                "destructive": tool.annotations.destructive_hint if tool.annotations else None,
            }
        )
    return {"tools": tools, "pinned": pins is not None, "at": datetime.now(UTC).isoformat()}


async def _login(folder: str) -> None:
    """The project's own `login`: a browser window on the Main PC, where Clark runs in the owner's desktop session. It
    ends by itself after ten minutes. A fixed command without a shell, and none of this process's environment."""
    proc = await asyncio.create_subprocess_exec(
        *(_uv(), "--directory", folder, "run", "--quiet", LOCAL["dooray"][0], "login"),
        env=get_default_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,  # it names the account
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    _, said = await proc.communicate()
    if proc.returncode:
        last = (said.decode("utf-8", "replace").strip().splitlines() or [f"exit code {proc.returncode}"])[-1]
        raise ops.OpError("failed", f"The sign-in did not finish: {printable(last, newlines=False)[:300]}")


_logins: dict[str, asyncio.Task] = {}  # the one sign-in window that is open, by its server's name


@ops.op("mcp.login", ops.Name)
async def mcp_login(db: Db, args: ops.Name, caller: ops.Caller) -> dict:
    """Opens the sign-in window of a local service, or waits for the one that is open; `{waiting}`: ask again."""
    row = await _row(db, args.name)
    if service_of(row) != "dooray":
        raise ops.OpError("refused", f"MCP server '{args.name}' has no sign-in window.")
    if (task := _logins.get(args.name)) is None:
        if _logins:
            raise ops.OpError("refused", "Another sign-in window is open on the Main PC. Finish or close it first.")
        if "--directory" not in row["args"][:-1]:
            raise ops.OpError("refused", "The command names no project folder.")
        folder = _project("dooray", row["args"][row["args"].index("--directory") + 1])
        task = _logins[args.name] = asyncio.create_task(_login(folder))
        task.add_done_callback(lambda t: (_logins.pop(args.name, None), t.cancelled() or t.exception()))
    done, _ = await asyncio.wait([task], timeout=ANSWER_SECONDS)
    if not done:
        return {"waiting": True}
    task.result()
    return {}


class Pin(ops.Args):
    name: str
    tools: dict[str, str] = Field(min_length=1)  # tool name -> the hash `mcp.test` showed


@ops.op("mcp.pin", Pin)
async def mcp_pin(db: Db, args: Pin, caller: ops.Caller) -> dict:
    """Pins the tools the owner saw (D-EM); one that changed since is refused. A tool the server no longer lists loses
    its pin."""
    row = await _row(db, args.name)
    out = await _listed(row)
    if "tools" not in out:
        raise ops.OpError("refused", "The server is not answering with its tools yet; test it (and sign in) first.")
    listed = {t.name: t for t in out["tools"]}
    if missing := [t for t in args.tools if t not in listed]:
        raise ops.OpError("not_found", f"MCP server '{args.name}' does not list {', '.join(missing)}.")
    if moved := [n for n, seen in args.tools.items() if mcp_client.tool_hash(listed[n]) != seen]:
        raise ops.OpError("refused", f"Changed since you looked: {', '.join(sorted(moved))}. Test again and review.")
    kept = {n: p for n, p in (row["tool_pins"] or {}).items() if n in listed}
    pins = kept | {n: mcp_client.tool_pin(listed[n]) for n in args.tools}
    await db.update("mcp_servers", {"tool_pins": pins}, id=row["id"])
    return {"pinned": len(pins)}


# --- the redirects ---

CALLBACKS = ("/ui/google/callback", "/ui/mcp/callback")


async def callback(db: Db, path: str, query: dict) -> tuple[int, str]:
    """A sign-in's redirect: (HTTP status, text for the browser). Only a pending `state` is acted on."""
    if path == "/ui/google/callback":
        end: str | ops.OpError | None = ops.OpError("failed", "Clark could not finish the sign-in. Try again.")
        try:
            end = await _google_done(db, query)
            return 200, f"Clark connected {end}. You can close this tab."
        except google.AlreadyConnected as e:
            end = ops.OpError("refused", f"{e.email} is connected already. Sign in on its own page to renew it.")
            return 400, end.message
        except google.GoogleError as e:
            why = (
                "This is not the account you chose to reconnect. Nothing was changed; sign in with that account."
                if e.reason == "another_account"
                else f"Clark did not connect the account: {e.reason}."
            )
            # a state that is not pending ends nothing: the browser loaded the redirect twice, and the first is at work
            end = None if e.reason == "state_mismatch" else ops.OpError("refused", why)
            return 400, why
        finally:
            _, ended = _ended.get(query.get("state", ""), (0, None))
            if end and ended and not ended.done():
                ended.set_result(end)
    _live(_mcp)
    state = query.get("state", "")
    pending = _mcp.get(state)
    if pending is None or pending[1].done():
        return 400, "Clark refused this sign-in (unknown or expired state)."
    if "error" not in query and "code" not in query:
        return 400, "Not a sign-in answer."
    for name in [n for n, url in _urls.items() if state in url]:
        del _urls[name]  # used: it opens nothing any more
    if "error" in query:
        pending[1].set_exception(ops.OpError("refused", f"The server refused the sign-in: {query['error']}."))
        return 400, "The MCP server refused the sign-in."
    pending[1].set_result(AuthorizationCodeResult(code=query["code"], state=query.get("state"), iss=query.get("iss")))
    return 200, "Clark is signed in to the MCP server. You can close this tab."
