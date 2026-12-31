"""`python -m clark.ui_api`: the UI WebSocket on 127.0.0.1:56337."""

import asyncio

from clark.kernel.proc import run_process
from clark.ui_api import budgets, catalog, server


async def main(db) -> None:
    async with asyncio.TaskGroup() as tg:
        tg.create_task(server.serve(db))
        tg.create_task(catalog.keep(db))
        tg.create_task(budgets.keep(db))


if __name__ == "__main__":
    run_process("ui-api", main)
