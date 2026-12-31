"""The owner check every listener for the owner's apps shares (device-link, ui-api): a live aal2
token of the owner of the hosted project, and a removed device kept out until a newer sign-in."""

import asyncio
from collections.abc import Callable
from datetime import datetime

from clark.common import hosted
from clark.protocol.contracts import EXPIRED, REFUSED, SIGNED_OUT

REMOVED, NOT_OWNER = SIGNED_OUT


class Refused(Exception):
    """The socket is closed with `code`; `reason` goes in the close frame and the `bye`."""

    def __init__(self, code: int, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


async def claims(auth: dict, verifier: Callable[[str], hosted.Verifier], token: str) -> dict:
    """The token's claims when it is a live aal2 token of the owner; Refused otherwise. `auth` is setting
    `devices.auth`."""
    if not auth.get("owner_user_id"):
        raise Refused(REFUSED, "no owner is set (finish setup in the Clark app)")
    try:  # synchronous, and may fetch the key set
        found = await asyncio.to_thread(verifier(auth["url"]).claims, token)
    except hosted.Refused as e:
        raise Refused(EXPIRED if e.reason == "expired" else REFUSED, e.reason) from None
    if found["sub"] != auth["owner_user_id"]:
        raise Refused(REFUSED, NOT_OWNER)
    return found


async def tombstone(db, device_id: str, claims: dict) -> None:
    """A device removed on the Devices page stays removed until the owner signs in again: Refused while the
    tombstone is not older than the sign-in; an older one is deleted. The comparison assumes the hosted GoTrue
    clock and the local DB clock agree within normal NTP drift."""
    rows = await db.select("removed_devices", id=device_id)
    if not rows:
        return
    if datetime.fromisoformat(rows[0]["removed_at"]).timestamp() >= hosted.signed_in_at(claims):
        raise Refused(REFUSED, REMOVED)
    await db.delete("removed_devices", id=device_id)
