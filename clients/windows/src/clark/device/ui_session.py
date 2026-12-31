"""The Windows UI app's access token: the app shares this computer's device session
(keyring clark.core/device.session), refreshed under `link.session_lock` so it and `device` never spend each other's
refresh token. One sign-in (`python -m clark.device signin`, or setup's) signs in both. The app runs `python -m
clark.device ui-token` for each access token."""

import json
import sys

from clark.common import hosted
from clark.common.text import printable
from clark.device import link


def token(out=sys.stdout) -> int:
    config = link.load_config()
    try:
        session = link.refresh_stored(config) if config is not None else None
    except hosted.HostedError as e:
        print(f"Refresh refused: {printable(e.reason, newlines=False)}", file=sys.stderr)
        return 1
    if config is None or session is None:
        print("Not signed in: python -m clark.device signin", file=sys.stderr)
        return 1
    out.write(
        json.dumps(
            {"access_token": session.access_token, "expires_at": session.expires_at, "device_id": config["device_id"]}
        )
        + "\n"
    )
    return 0
