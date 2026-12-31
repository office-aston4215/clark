"""`python -m clark.memory`: the `memory` process. Its worker embeds and extracts new memories and ingests the
owner's folders; its server answers the memory tools, as MCP on 127.0.0.1:56335 and on the loopback port
127.0.0.1:56336 for Agents and `ui-api`. Both use the one set of models in `clark.memory.models`."""

import asyncio

import uvicorn

from clark.kernel import proc
from clark.kernel.proc import run_process
from clark.memory.server import app, loopback
from clark.memory.worker import passes


def _listener(asgi, port: int) -> uvicorn.Server:
    # log_config None keeps Clark's process log; no access log (the probe would fill it every heartbeat)
    return uvicorn.Server(uvicorn.Config(asgi, host=loopback.HOST, port=port, log_config=None, access_log=False))


async def main(db) -> None:
    url = (await db.setting("devices.auth"))["url"]
    urls = [f"http://{loopback.HOST}:{port}/alive" for port in (app.PORT, loopback.LOOPBACK_PORT)]
    worker = passes.Memory(db)
    async with asyncio.TaskGroup() as tg:  # the beat needs both listeners and a worker that is not stalled
        tg.create_task(_listener(app.mcp_app(db, url), app.PORT).serve())
        tg.create_task(_listener(app.loopback_app(db, worker.stalled), loopback.LOOPBACK_PORT).serve())
        tg.create_task(proc.self_probe("memory", urls))
        tg.create_task(passes.run(db, worker))


if __name__ == "__main__":
    run_process("memory", main)
