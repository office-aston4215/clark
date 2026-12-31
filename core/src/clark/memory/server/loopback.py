"""The client side of memory's loopback port, shared by the Agents' memory tools and ui-api's Memory page. Light on
purpose: it imports no MCP, Starlette or JWT code."""

import httpx
import keyring

from clark.common.config import KEYRING_SERVICE, LOOPBACK_KEY
from clark.common.http_pool import borrow
from clark.common.logs import RUN, RUN_HEADER

HOST = "127.0.0.1"
LOOPBACK_PORT = 56336  # the Agents' and ui-api's port (the MCP port is app.py's PORT)
URL = f"http://{HOST}:{LOOPBACK_PORT}/call"
NOT_RUNNING = "memory is not running"


LOOPBACK_SILENCE_SECONDS = 120  # the read timeout, as Clark's other HTTP clients: an answer silent this long is an
# error, never a bound on a call that answers. A first model load slower than this fails once; the next call finds it.


def client() -> httpx.AsyncClient:
    # trust_env=False: no system or environment proxy ever sees the key.
    return httpx.AsyncClient(timeout=httpx.Timeout(None, read=LOOPBACK_SILENCE_SECONDS), trust_env=False)


async def call(caller: str, tool: str, args: dict, task: str | None = None) -> dict:
    """memory's answer, {"result": ...} or {"error": text}; an unreachable or refusing port is an error too. `task`:
    the task an Agent writes in, from which memory reads where the memory came from (D-GC)."""
    body = {"caller": caller, "tool": tool, "args": args, **({"task": task} if task else {})}
    key = keyring.get_password(KEYRING_SERVICE, LOOPBACK_KEY) or ""
    try:
        async with borrow("memory-loopback", client) as http:
            r = await http.post(URL, headers={"X-Clark-Key": key, RUN_HEADER: RUN.get()()}, json=body)
    except httpx.ConnectError:
        return {"error": NOT_RUNNING}
    except httpx.TransportError as e:
        return {"error": f"memory did not answer ({type(e).__name__})"}
    if r.status_code == 403:
        return {"error": "memory refused the loopback key (run setup)"}
    if r.status_code != 200:
        return {"error": f"memory answered HTTP {r.status_code}"}
    try:
        answer = r.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or not ({"result", "error"} & answer.keys()):
        return {"error": "memory answered something other than its JSON"}
    return answer
