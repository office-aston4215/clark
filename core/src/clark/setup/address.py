"""`python -m clark.setup address`: this Main Computer's address, tunnel and push key from worker/clark-hub (D-HQ),
after the sign-in and before the background processes start, so they start with the address. The tunnel token is stored
last: with it the computer is set up, without it the next run starts over, and the hub gives the same address again."""

import asyncio

import keyring
import tzlocal
from keyring.errors import KeyringError
from pydantic import BaseModel, ConfigDict, ValidationError

from clark.common import config, hosted
from clark.common.wsl import SetupError
from clark.device import link
from clark.external import hub, tunnel
from clark.kernel import settings_spec
from clark.kernel.db import Db

# The baseline migration's seeds that are the owner's own; one still in place is replaced, a changed one is the user's.
SEEDED_HOOKS = "https://clark-api.aston4215.com/hooks"
SEEDED_ZONE = "Asia/Seoul"
SEEDED_PROJECT = "clark-517201"

REFUSED = {
    "main_pc_exists": "main_pc_exists: this account already has a Main PC.",
    "full": "The address service has no room for another Main PC. Ask the person who invited you.",
    "not_invited": "This account may not use the address service. Ask the person who invited you.",
    "too_many": "Too many attempts. Wait a minute, then try again.",
}


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")

    move: bool = False  # take the address from the Main PC that has it


def _ask(move: bool) -> hub.Address:
    device = link.load_config()
    try:
        session = link.refresh_stored(device) if device is not None else None
    except hosted.HostedError as e:
        if not link.refused(e):
            raise
        session = None
    if session is None:
        raise SetupError("signed_out: Sign in on this computer first.")  # the app then shows its sign-in
    try:
        return hub.address(session.access_token, move)
    except hub.HubError as e:
        if e.status is None:
            raise SetupError(f"Cannot reach the address service ({e.reason}). Check the network connection.") from None
        raise SetupError(REFUSED.get(e.reason, f"The address service refused: {e.reason} ({e.status}).")) from None


async def _own_settings(host: str) -> None:
    db = await Db.connect(config.Config.load(), "owner")

    async def put(key: str, value) -> None:
        await db.update("settings", {"value": value}, key=key)

    if await db.setting("hooks.public_url") == SEEDED_HOOKS:
        await put("hooks.public_url", f"https://{host}/hooks")
    if await db.setting("schedules.default_timezone") == SEEDED_ZONE:
        try:
            zone = settings_spec.SPEC["schedules.default_timezone"].validate_python(tzlocal.get_localzone_name())
        except (ValidationError, LookupError):  # a zone Windows cannot name: the user sets it on the Settings page
            zone = SEEDED_ZONE
        if zone != SEEDED_ZONE:
            await put("schedules.default_timezone", zone)
    pubsub = await db.setting("google.pubsub")
    if host != config.API_HOST and pubsub["project"] == SEEDED_PROJECT:
        await put("google.pubsub", {**pubsub, "project": ""})


def _keep(name: str, secret: str) -> None:
    try:
        keyring.set_password(config.KEYRING_SERVICE, name, secret)
    except KeyringError as e:
        raise SetupError(f"The keyring refused a value: {e}") from None


def address(args: Address) -> dict:
    if keyring.get_password(config.KEYRING_SERVICE, tunnel.TOKEN_KEY):
        return {"host": None}  # set up already
    given = _ask(args.move)
    config.store_api_host(given.host)
    _keep(config.PUSH_KEY, given.push_key)
    asyncio.run(_own_settings(given.host))
    _keep(tunnel.TOKEN_KEY, given.tunnel_token)
    return {"host": given.host}
