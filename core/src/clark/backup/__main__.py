"""`python -m clark.backup`: one backup run, started by `system`'s timer (or Settings → Backup, in `ui-api`).
`python -m clark.backup restore FILE`: a restore (`restore.py`), started by Settings → Backup."""

import asyncio
import logging
import sys

from clark.backup import dump
from clark.common.config import Config
from clark.common.logs import start_logging
from clark.kernel.db import Db

log = logging.getLogger("clark.backup")


async def _main(argv: list[str]) -> None:
    db = await Db.connect(Config.load(), "system")
    if argv[:1] == ["restore"] and len(argv) == 2:
        from clark.backup import restore

        await restore.restore(db, restore.path_of(argv[1]))
    else:
        await dump.run_backup(db)


def main(argv: list[str] | None = None) -> int:
    start_logging("backup")
    try:
        asyncio.run(_main(sys.argv[1:] if argv is None else argv))
    except Exception:
        log.exception("backup failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
