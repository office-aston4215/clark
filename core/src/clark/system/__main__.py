"""`python -m clark.system`: the trigger loops, the notifier and the periodic work."""

import asyncio

from clark.kernel.db import Db
from clark.kernel.proc import run_process
from clark.notifier import state
from clark.system import periodic
from clark.trigger import loops


async def main(db: Db) -> None:
    async with asyncio.TaskGroup() as tg:
        tg.create_task(loops.run(db))
        tg.create_task(state.run(db))  # its passes write the `alive` beat
        tg.create_task(periodic.sweeps(db))
        tg.create_task(periodic.backups(db))
        tg.create_task(periodic.maintenance(db))


if __name__ == "__main__":
    run_process("system", main)
