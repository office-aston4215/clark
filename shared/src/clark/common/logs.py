"""Every Clark process's log file: one rotating file per process name under the data folder."""

import asyncio
import faulthandler
import logging
import logging.handlers
import os
import re
import sys
import threading
import traceback
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from clark.common.runtime import DATA_ROOT

LOG_DIR = DATA_ROOT / "logs"  # repo root, not cwd: the same place however started
LOG_ROTATE_BYTES = 10 * 1024 * 1024  # D-BB: a log file starts a new one at this size
LOG_KEEP = 10  # rotated files kept beside the current one
RUN_HEADER = "X-Clark-Run"  # a request to another Clark process names the run it is for (`config.control_headers`)
# The run (`tool_calls.run_id`) this context works for; every log line names it. A callable, because a context can
# outlive a run: Core's one Claude Code session is opened in one run and calls tools in the later ones.
RUN: ContextVar[Callable[[], str]] = ContextVar("clark_run", default=str)


def log_path(name: str) -> Path:
    # Names like agent:core: ':' is not allowed in a Windows file name.
    return LOG_DIR / f"{name.replace(':', '-')}.log"


class RotatingLog(logging.handlers.RotatingFileHandler):
    """A rotation Windows refuses, because another program has one of the files open, waits: the lines go on in the
    current file and the next one tries again. The stock handler loses each such line, and by moving the old files up
    at every try it deletes them all."""

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None  # pyright: ignore[reportAttributeAccessIssue] - as the stock handler does
        try:
            for path in (self.baseFilename, *(f"{self.baseFilename}.{i}" for i in range(1, self.backupCount + 1))):
                if os.path.exists(path):
                    os.rename(path, path)  # refused exactly when the real rename would be
        except OSError:
            self.stream = self._open()
            return
        super().doRollover()


def _outline(e: traceback.TracebackException) -> str:
    """What `e` is and where it was raised, with its causes and members. Never its text: that quotes the value at fault
    (a message's body, a key, what a screen showed)."""
    before = e.__cause__ or (None if e.__suppress_context__ else e.__context__)
    parts = [_outline(before) + "which led to:\n"] if before else []
    parts += [*e.stack.format(), f"{e.exc_type.__module__}.{e.exc_type.__qualname__}\n" if e.exc_type else "?\n"]
    parts += [f"member {i}:\n{_outline(member)}" for i, member in enumerate(e.exceptions or (), 1)]
    return "".join(parts)


def _unhandled(where: str, kind: type[BaseException], e: BaseException | None, tb) -> None:
    outline = _outline(traceback.TracebackException(kind, e, tb)) if e else kind.__qualname__
    logging.getLogger("clark.unhandled").critical("%s\n%s", where, outline.rstrip())


def _on_main(kind, e, tb) -> None:
    if not issubclass(kind, KeyboardInterrupt):
        _unhandled("the process ends on an exception", kind, e, tb)
    if sys.stderr and sys.stderr.isatty():  # a developer's foreground run; under the supervisor stderr is a file too
        sys.__excepthook__(kind, e, tb)


def _on_thread(args) -> None:
    if args.exc_type is not SystemExit:  # as the stock hook: a thread may end itself
        _unhandled(
            f"a thread ended on an exception: {args.thread.name if args.thread else '?'}",
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
        )


def _on_unraisable(args) -> None:
    _unhandled("an exception nothing could receive", args.exc_type, args.exc_value, args.exc_traceback)


def _outline_asyncio(record: logging.LogRecord) -> bool:
    """asyncio logs a task's or a callback's lost exception itself, quoting the exception and the callback's arguments:
    the same outline in their place, with the coroutine that names the task."""
    if record.levelno >= logging.ERROR:
        text = record.getMessage()
        coro = re.search(r"coro=<(.+? at .+?:\d+)>", text)
        lines = [text.partition("\n")[0].partition("(")[0], *([coro[1]] if coro else [])]
        if record.exc_info and (e := record.exc_info[1]):
            lines.append(_outline(traceback.TracebackException.from_exception(e)).rstrip())
        record.msg, record.args, record.exc_info = "\n".join(lines), None, None
    return True


def _keep_unhandled(name: str) -> None:
    """Nothing dies unseen: an exception no code caught goes to the process's log, a native crash's stacks to stderr
    (the supervisor writes a child's to its .out file) or, with none, to the .out file this process then owns."""
    sys.excepthook, threading.excepthook, sys.unraisablehook = _on_main, _on_thread, _on_unraisable
    logging.getLogger(asyncio.__name__).addFilter(_outline_asyncio)
    if not faulthandler.is_enabled():
        # Left open for the process's life. ponytail: this file never rotates; it grows by a crash's stacks only.
        faulthandler.enable(sys.stderr or log_path(name).with_suffix(".out").open("a", encoding="utf-8"))


def _name_run(record: logging.LogRecord) -> bool:
    record.run = f" run={run}" if (run := RUN.get()()) else ""
    return True


def start_logging(name: str) -> None:
    """utf-8 output, the process's log file and what nobody caught in it. Call early to log startup failures; a second
    call does nothing."""
    if sys.stdout:  # None under pythonw.exe (the supervisor started by Task Scheduler)
        sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue] - a TextIOWrapper
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingLog(log_path(name), maxBytes=LOG_ROTATE_BYTES, backupCount=LOG_KEEP, encoding="utf-8", delay=True)
    handler.addFilter(_name_run)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s%(run)s: %(message)s", handlers=[handler]
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request otherwise
    _keep_unhandled(name)
