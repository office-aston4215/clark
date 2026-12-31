"""Firebase Cloud Messaging, HTTP v1, sent with the core Google account's own OAuth token (D-AX)."""

from typing import Literal

from clark.kernel.google import GoogleApi, GoogleError

SEND_URL = "https://fcm.googleapis.com/v1/projects/{project}/messages:send"
UNREGISTERED = "UNREGISTERED"  # google._reason puts FCM's error detail code here


class Unregistered(GoogleError):
    """The token is no longer valid (app removed or token renewed): the caller forgets it."""


async def send(
    api: GoogleApi, project: str, token: str, data: dict[str, str], priority: Literal["high", "normal"]
) -> None:
    """A data-only message: the app draws the notification itself with a fixed id. `collapse_key` lets FCM keep only
    the newest of those queued while the phone is off."""
    message = {"token": token, "data": data, "android": {"priority": priority, "collapse_key": "clark"}}
    try:  # retry=False: the notifier retries on its next wake, and its liveness beat waits on this call
        await api.call("POST", SEND_URL.format(project=project), json={"message": message}, retry=False)
    except GoogleError as e:
        if e.reason == UNREGISTERED:
            raise Unregistered(e.reason, e.status) from None
        raise
