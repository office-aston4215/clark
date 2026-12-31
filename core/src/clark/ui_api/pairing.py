"""Pairing codes (Devices, Add device): six digits that tell a new device where the Main PC is, before its sign-in. A
code grants nothing: no token, no account. It lives in this process's memory only, is never logged, and works once,
within CODE_SECONDS; a new one ends the one before. The two paths a device without a sign-in may ask are under `/ui`,
the tunnel's route: the page a phone's camera opens from the QR code, and the lookup."""

import asyncio
import hmac
import json
import re
import secrets
import time
from collections import deque
from http import HTTPStatus

from clark.common.config import api_host
from clark.kernel.db import Db
from clark.ui_api import ops

PAGE_PATH = "/ui/pair"  # the code follows as the fragment, which a browser sends to nobody
FIND_PATH = "/ui/pair/find"
CODE_HEADER = "Clark-Pairing-Code"  # not in the address: proxies log addresses
CODE_SECONDS = 600
WAIT_SECONDS = 20  # one `pairing.wait` holds this long before it answers "waiting"
# Lookups in any CODE_SECONDS, right or wrong: a guesser meets a code with a chance of 60 in a million at most.
TRIES = 10
TRIES_OVERALL = 60


class Codes:
    def __init__(self, now=time.monotonic):
        self.now = now
        self.code = ""
        self.ends = 0.0
        self.used: asyncio.Future[bool] | None = None  # True: a device used it; False: a newer code replaced it
        self.tries: deque[tuple[float, str]] = deque()  # when and from where; never longer than TRIES_OVERALL

    def new(self) -> str:
        self._end(False)
        self.code = f"{secrets.randbelow(10**6):06}"
        self.ends = self.now() + CODE_SECONDS
        self.used = asyncio.get_running_loop().create_future()
        return self.code

    def _end(self, used: bool) -> None:
        self.code = ""
        if self.used is not None and not self.used.done():
            self.used.set_result(used)

    def allowed(self, source: str) -> bool:
        """Counts a lookup from `source`; False when it, or everyone together, asked too often."""
        now = self.now()
        while self.tries and self.tries[0][0] <= now - CODE_SECONDS:
            self.tries.popleft()
        if len(self.tries) >= TRIES_OVERALL or sum(s == source for _, s in self.tries) >= TRIES:
            return False
        self.tries.append((now, source))
        return True

    def redeem(self, typed: str) -> bool:
        """True once for the live code. Unknown, expired, used and none at all are one answer, in the same time."""
        same = hmac.compare_digest(typed.encode(), (self.code or "------").encode())
        if not (same and self.code and self.now() < self.ends):
            return False
        self._end(True)
        return True


codes = Codes()


@ops.op("pairing.start", ops.NoArgs, wakes=False)
async def start(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    """A new code, the address it leads to, and the link of its QR code."""
    await ops.need_tunnel()
    code, host = codes.new(), api_host()
    return {"code": code, "host": host, "link": f"https://{host}{PAGE_PATH}#{code}", "seconds": CODE_SECONDS}


class Code(ops.Args):
    code: str


@ops.op("pairing.wait", Code, wakes=False)
async def wait(db: Db, args: Code, caller: ops.Caller) -> dict:
    """What became of the code: `{state: used | ended}`, or `{waiting}`: ask again."""
    used, left = codes.used, codes.ends - codes.now()
    if used is None or not hmac.compare_digest(args.code.encode(), codes.code.encode()) or left <= 0:
        # used between two waits: only the newest code can say so
        return {"state": "ended"} if used is None or not used.done() or not used.result() else {"state": "used"}
    done, _ = await asyncio.wait([used], timeout=min(WAIT_SECONDS, left))
    if not done:
        return {"waiting": True}
    return {"state": "used" if used.result() else "ended"}


# --- before the sign-in: anyone on the internet may ask these ---

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Clark</title><style>
body { margin: 0; min-height: 100vh; display: grid; place-content: center; padding: 24px; box-sizing: border-box;
  background: #000; color: #a3a3a3; font: 15px/1.5 system-ui, sans-serif; text-align: center }
h1 { color: #fff; font-size: 22px; margin: 0 0 8px } p { margin: 0 0 24px; max-width: 320px }
a { background: #ededed; color: #000; border-radius: 24px; padding: 13px; text-decoration: none }
</style></head><body><h1>Connect to the Main PC</h1>
<p id="text">Clark must be installed on this phone. The sign-in follows in the app.</p>
<a id="open" hidden>Open Clark</a>
<script>
const code = location.hash.slice(1), open = document.getElementById("open");
if (/^[0-9]{6}$/.test(code)) {
  const host = encodeURIComponent(location.host + location.pathname.replace(/\/ui\/pair$/, ""));
  open.href = "clark://pair?host=" + host + "&code=" + code;
  open.hidden = false;
} else document.getElementById("text").textContent = "This link has no pairing code. Scan the QR code again.";
</script></body></html>
"""
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}


def answer(path: str, headers, peer: str) -> tuple[HTTPStatus, str, str, dict[str, str]] | None:
    """(status, content type, body, more headers) for the two paths, None for any other. `peer`: the socket's address,
    which is the tunnel's own for everyone outside; Cloudflare then names the caller and overwrites a forged name."""
    if path == PAGE_PATH:
        return HTTPStatus.OK, "text/html; charset=utf-8", PAGE, PAGE_HEADERS
    if path != FIND_PATH:
        return None
    typed = headers.get_all(CODE_HEADER)
    source = (headers.get_all("CF-Connecting-IP") or [peer])[0]

    def said(status: HTTPStatus, **body: str):
        return status, "application/json", json.dumps(body), {}

    if not codes.allowed(source):
        return said(HTTPStatus.TOO_MANY_REQUESTS, error="too_many")
    if len(typed) != 1 or not re.fullmatch(r"[0-9]{6}", typed[0]) or not codes.redeem(typed[0]):
        return said(HTTPStatus.NOT_FOUND, error="unknown_code")
    return said(HTTPStatus.OK, host=api_host())
