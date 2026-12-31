"""The process log: what nobody caught is in it once, without the values an exception carries; a rotation another
program blocks loses nothing. Each case runs in its own process: the hooks are the process's."""

import subprocess
import sys

import pytest

SECRET = "hunter2-body"


ESCAPES = {
    "main": "raise ValueError(SECRET)",
    "chained": "try:\n    raise KeyError(SECRET)\nexcept KeyError as e:\n    raise RuntimeError(SECRET) from e",
    "group": "raise ExceptionGroup(SECRET, [ValueError(SECRET)])",
    "thread": "def work(): raise ValueError(SECRET)\nt = threading.Thread(target=work); t.start(); t.join()",
    "unraisable": "class X:\n    def __del__(self): raise ValueError(SECRET)\nX()",
    "task": "async def work(): raise ValueError(SECRET)\n"
    "async def main():\n    t = asyncio.create_task(work()); await asyncio.sleep(0); await asyncio.sleep(0); del t\n"
    "asyncio.run(main())",
    "callback": "def work(body): raise ValueError(body)\n"
    "async def main():\n    asyncio.get_running_loop().call_soon(work, SECRET); await asyncio.sleep(0.01)\n"
    "asyncio.run(main())",
}


def run(tmp_path, code: str, *, python: str = sys.executable) -> subprocess.CompletedProcess[str]:
    head = (
        "import asyncio, faulthandler, logging, sys, threading\nfrom pathlib import Path\nfrom clark.common import logs\n"
        f"logs.LOG_DIR = Path({str(tmp_path)!r})\nSECRET = sys.argv[1]\n"
    )
    return subprocess.run([python, "-c", head + code, SECRET], capture_output=True, text=True, check=False, timeout=60)


@pytest.mark.parametrize("route", ESCAPES)
def test_what_nobody_caught_is_logged_once_without_its_values(tmp_path, route):
    done = run(tmp_path, "logs.start_logging('t')\n" + ESCAPES[route])
    text = (tmp_path / "t.log").read_text(encoding="utf-8")
    assert text.count("clark.unhandled") + text.count("ERROR asyncio") == 1, text
    assert "Error" in text and 'File "<string>"' in text
    if route in ("chained", "group"):  # the cause and the members are named too
        assert "KeyError" in text or "ValueError" in text
    assert SECRET not in text + done.stdout + done.stderr


def test_an_unfinished_task_is_named(tmp_path):
    run(
        tmp_path,
        "logs.start_logging('t')\nasync def lost(): await asyncio.Event().wait()\n"
        "async def main():\n    loop = asyncio.get_running_loop()\n"
        "    loop.call_exception_handler({'message': 'Task was destroyed but it is pending!', 'task': asyncio.create_task(lost())})\n"
        "asyncio.run(main())",
    )
    text = (tmp_path / "t.log").read_text(encoding="utf-8")
    assert "Task was destroyed but it is pending!" in text and "lost()" in text


def test_a_thread_that_exits_on_purpose_is_no_error(tmp_path):
    run(
        tmp_path,
        "logs.start_logging('t')\nt = threading.Thread(target=sys.exit); t.start(); t.join()\nlogging.info('end')",
    )
    assert "unhandled" not in (tmp_path / "t.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("console", [True, False])
def test_a_native_crash_leaves_its_stack(tmp_path, console):
    """With no stderr (pythonw: the supervisor) the stack goes to the process's own .out file."""
    done = run(
        tmp_path, ("" if console else "sys.stderr = None\n") + "logs.start_logging('t')\nfaulthandler._sigsegv()"
    )
    text = done.stderr if console else (tmp_path / "t.out").read_text(encoding="utf-8")
    assert done.returncode != 0 and "Segmentation fault" in text and "<string>" in text


@pytest.mark.parametrize("held", ["t.log", "t.log.3"])
def test_a_held_file_postpones_the_rotation(tmp_path, held):
    """Windows cannot rename a file another program has open. The lines go on in the current file and no old one
    goes."""
    for i in range(1, 11):
        (tmp_path / f"t.log.{i}").write_text(f"old{i};")
    run(
        tmp_path,
        "logs.LOG_ROTATE_BYTES = 300\nlogs.start_logging('t')\nlogging.info('y' * 250)\n"
        f"held = open(logs.LOG_DIR / {held!r})\nfor i in range(30): logging.info('line%d;', i)\n"
        "old = sum(p.read_text().startswith('old') for p in logs.LOG_DIR.iterdir())\n"
        "held.close()\nlogging.info('old files: %d;', old)",
    )
    current = (tmp_path / "t.log").read_text(encoding="utf-8")
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.iterdir())
    assert [i for i in range(30) if f"line{i};" not in text] == []
    assert "old files: 10;" in current and "line" not in current  # rotated once it was free


def test_a_runs_id_is_in_its_lines_also_in_the_process_it_asks(tmp_path):
    """The caller's header names the run to the process it calls; a caller without the key names nothing."""
    run(
        tmp_path,
        "from clark.common import config\nlogs.start_logging('t')\n"
        "config.control_key = lambda: 'k'\n"
        "def caller():\n    logs.RUN.set(lambda: 'r-1'); logging.info('asking'); return config.control_headers()\n"
        "def asked(headers): config.control_key_ok(headers); logging.info('asked')\n"
        "import contextvars\n"
        "headers = contextvars.copy_context().run(caller)\n"
        "contextvars.copy_context().run(asked, headers)\n"
        "contextvars.copy_context().run(asked, headers | {'X-Clark-Key': 'wrong'})\nlogging.info('idle')",
    )
    said = [line.split(" ", 3)[3] for line in (tmp_path / "t.log").read_text(encoding="utf-8").splitlines()]
    assert said == ["root run=r-1: asking", "root run=r-1: asked", "root: asked", "root: idle"]
