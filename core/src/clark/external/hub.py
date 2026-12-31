"""The Worker at clark.aston4215.com (worker/clark-hub, D-HQ): this computer's address and tunnel at the first sign-in,
and pushes for a Main PC without a Firebase account of its own.

An error carries the Worker's short word only: no answer, token or key is put into one or logged."""

import re
from dataclasses import dataclass, field

import httpx

from clark.common import http_pool
from clark.common.config import ADDRESS

HUB_URL = "https://clark.aston4215.com/hub"


class HubError(Exception):
    """`reason`: the Worker's word (main_pc_exists, full, blocked, UNREGISTERED, ...), `http_error` for another answer,
    `answer` for one that cannot be used, or the name of the connection's failure, then without `status`."""

    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class Address:
    host: str
    tunnel_token: str = field(repr=False)
    push_key: str = field(repr=False)


def _checked(response: httpx.Response) -> httpx.Response:
    if response.is_success:
        return response
    try:
        reason = response.json()["error"]
    except (ValueError, KeyError, TypeError):  # not JSON, or not the Worker's
        reason = None
    raise HubError(reason if isinstance(reason, str) else "http_error", response.status_code)


def _bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def address(access_token: str, move: bool, *, transport: httpx.BaseTransport | None = None) -> Address:
    """The account's address, the same at every call. `move`: take it from the Main PC that has it."""
    try:
        with httpx.Client(timeout=http_pool.TIMEOUT, transport=transport) as http:
            response = http.post(f"{HUB_URL}/address", json={"move": move}, headers=_bearer(access_token))
    except httpx.HTTPError as e:
        raise HubError(type(e).__name__) from None
    status = _checked(response).status_code
    try:
        given = Address(**{name: response.json()[name] for name in ("host", "tunnel_token", "push_key")})
        if re.fullmatch(ADDRESS, given.host) and given.tunnel_token and given.push_key:
            return given
    except (ValueError, KeyError, TypeError):
        pass
    raise HubError("answer", status)


async def push(
    key: str, token: str, data: dict[str, str], priority: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    """One data-only message to the app with FCM token `token`."""
    message = {"token": token, "data": data, "priority": priority}
    try:
        async with httpx.AsyncClient(timeout=http_pool.TIMEOUT, transport=transport) as http:
            response = await http.post(f"{HUB_URL}/push", json=message, headers=_bearer(key))
    except httpx.HTTPError as e:
        raise HubError(type(e).__name__) from None
    _checked(response)
