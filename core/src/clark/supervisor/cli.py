"""The `clark` script: `clark run PROCESS` runs one process of `processes.py`'s table in the foreground, `clark stats`
prints what Clark did lately (`stats.py`)."""

import argparse
import asyncio
import importlib
import sys

from clark.common import __version__
from clark.common.config import Config
from clark.kernel.db import Db
from clark.kernel.proc import run_process
from clark.supervisor import stats
from clark.supervisor.processes import FIXED


def run(name: str) -> int:
    """`clark run <name>`: one process in the foreground. The modules are imported here, not at the top, so a
    process that is not installed yet cannot break the others."""
    if name == "supervisor":
        from clark.supervisor.__main__ import main

        main()
    elif name == "device":  # no Db and no heartbeat: its own main
        from clark.device.__main__ import main

        return main([])
    elif name in FIXED:
        run_process(name, importlib.import_module(f"{FIXED[name].module}.__main__").main)
    elif name.startswith("agent:"):
        from clark.agent.__main__ import main

        main(["--agent", name.removeprefix("agent:")])
    else:
        print(f"Unknown process: {name} ({', '.join(['supervisor', *FIXED, 'agent:<slug>'])})", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """`clark run PROCESS` (the `clark` script): a developer's foreground run, or `clark stats`."""
    parser = argparse.ArgumentParser(prog="clark")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "run", help=f"run one process in the foreground (supervisor, {', '.join(FIXED)}, agent:<slug>)"
    ).add_argument("process")
    commands.add_parser(
        "stats", help="runs, failures, model and tool times, restarts and crashes; read only"
    ).add_argument("--hours", type=float, default=24)
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    if args.command == "stats":

        async def connect() -> Db:
            return await Db.connect(Config.load())

        print("\n".join(asyncio.run(stats.report(connect, args.hours))))
        return 0
    return run(args.process)
