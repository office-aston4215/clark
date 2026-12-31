"""`python -m clark.supervisor`: started by Task Scheduler at logon (`clark.device.tasks`)."""

import logging

from clark.common.config import Config
from clark.common.logs import start_logging
from clark.kernel.db import Db
from clark.kernel.proc import run_process
from clark.supervisor.disk import local_disk
from clark.supervisor.runner import Runner, kill_children_on_exit, single_instance
from clark.supervisor.stack import local_watch

NAME = "supervisor"

log = logging.getLogger("clark.supervisor")


def main() -> None:
    start_logging(NAME)  # before anything that can fail: pythonw has no console to show it
    mutex = single_instance()  # held until this process ends
    if mutex is None:
        log.info("another supervisor runs on this PC (in any logon session); this one exits")
        return
    kill_children_on_exit()

    async def run(db: Db) -> None:
        cfg = Config.load()
        local = cfg.mode == "local"
        await Runner(db, local, local_watch(cfg, db) if local else None, local_disk(db) if local else None).run()

    run_process(NAME, run)


if __name__ == "__main__":
    main()
