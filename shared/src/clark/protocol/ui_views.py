"""What each view of `ui-api` holds (`ui.View.data`). Core builds these models, so a wrong shape fails there;
`python -m clark.protocol.kotlin` writes the app's classes (UiViews.kt). A new field is safe for installed apps, which
ignore what they do not know; one renamed or removed raises `ui.UI_PROTOCOL`."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountTrigger(_View):
    """A trigger that reads a Google account."""

    agent: str  # the Agent it starts (slug)
    kind: str  # gmail, calendar


class GoogleAccount(_View):
    """A connected Google account."""

    email: str
    pubsub: bool  # new mail reaches Clark as it arrives
    fcm: bool  # its project sends the phone's pushes
    services: list[str]  # what the owner granted: Gmail, Calendar, Drive
    checked_at: str | None  # the last token refresh that gave an answer; null: not checked yet
    sign_in: bool  # that refresh found the sign-in over, or missing here
    used_by: list[str]  # Agent slugs
    triggers: list[AccountTrigger]  # while there is one, the account cannot be removed


class McpTool(_View):
    """A tool the owner accepted."""

    name: str
    about: str  # the first line of its description


class McpServer(_View):
    """An external MCP server; its env values never leave the keyring."""

    name: str
    transport: Literal["stdio", "http"]
    where: str | None  # the command, or the URL
    args: list[str]
    enabled: bool
    env_keys: list[str]
    pinned: int | None  # pinned tools; none: it was never pinned
    tools: list[McpTool]  # the pinned ones, by name
    testing: bool
    used_by: list[str]  # Agent slugs
    service: str | None = None  # the `Service.id` it is; none: another server
    credential: Literal["token", "client"] | None = None  # what the owner gave to sign in with, kept in the keyring


class Service(_View):
    """A service the app offers by name."""

    id: str  # the app knows its logo by it
    name: str
    about: str
    # google: `google.connect`; oauth: in the browser; token: an access token; client: the owner's own OAuth client and
    # then the browser; local: a project on the Main PC that signs in by itself
    sign_in: Literal["google", "oauth", "token", "client", "local"]
    http: str | None = None  # the URL it is added with
    folder: str | None = None  # local: where the project usually is
    key: str | None = None  # token: what the service calls it
    note: str | None = None  # what the owner must know or prepare
    link: str | None = None  # where to prepare it
    setup: str | None = None  # local: a command to run on the Main PC, `{folder}` in it
    setup_note: str | None = None
    login: bool = False  # `mcp.login` runs that command
    added: bool = False


class ConnectionsView(_View):
    """View `connections`."""

    google: list[GoogleAccount]
    mcp: list[McpServer]
    services: list[Service] = []  # an older ui-api tells none
    redirect: str | None = None  # the redirect URL of every MCP sign-in, for an OAuth client the owner registers
    push_ready: bool = False  # the phone's pushes need no Google account here
    pubsub_project: str | None = None  # the Google Cloud project of new mail; "": none yet; null: an older ui-api
