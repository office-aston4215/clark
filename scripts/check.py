"""Checks against the isolated clark-test project. Start with scripts/test_stack.py.
Never pauses, migrates or cleans up the installed Clark.
"""

import asyncio
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = ("shared", "core", "clients/windows")  # each has its own tests/ and runs pytest from its own folder
sys.path.insert(0, str(ROOT / "shared" / "src"))

from clark.common.config import Config
from clark.common.wsl import resolve_exe

UNREADABLE_LOCK_SECONDS = 2 * 3600  # a lock without a readable pid is stale only after this
CLOCK_SLACK_SECONDS = 60  # the clock may be set back between the owner's start and its lock
OWNER_ONLY = "needs the owner's desktop"  # clark.common.testing: the `screen` tests, the only skip the gate accepts
SKIPPED = re.compile(rf"^SKIPPED \[(\d+)\](?!.*{OWNER_ONLY})", re.MULTILINE)


def lock_path() -> Path:
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    return (ROOT / common).resolve().parent / ".superpowers" / "db-test.lock"


def _run(argv: list[str], cwd: Path | None = None, input: bytes | None = None) -> tuple[int, str]:
    # Keep long-running test output visible while retaining it for the skipped-test check.
    with subprocess.Popen(
        argv,
        cwd=cwd or ROOT,
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as process:
        if input is not None:
            output = process.communicate(input)[0]
            print(output.decode("utf-8", "replace"), flush=True)
        else:
            parts = []
            assert process.stdout is not None
            while chunk := process.stdout.read1(65536):
                parts.append(chunk)
                print(chunk.decode("utf-8", "replace"), end="", flush=True)
            output = b"".join(parts)
            process.wait()
    return process.returncode, output.decode("utf-8", "replace")


def _py(*args: str) -> bool:
    return _run([sys.executable, "-m", *args])[0] == 0


def step_ruff() -> bool:
    lint, layout = _py("ruff", "check"), _py("ruff", "format", "--check")  # both, so one run shows everything
    return lint and layout


def step_pyright() -> bool:
    return _py("pyright")


def step_pytest() -> bool:
    ok, skipped = True, 0
    for member in MEMBERS:
        code, text = _run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"], cwd=ROOT / member)
        ok &= code == 0
        skipped += sum(int(n) for n in SKIPPED.findall(text))
    if skipped:
        print(f"{skipped} tests skipped: a test the gate did not run is not a pass (reasons above)")
    return ok and not skipped


def _focused_pytest(args: list[str]) -> bool:
    """`--pytest core/tests/agent/test_x.py -q`: runs in the member that the first path belongs to."""
    for member in MEMBERS:
        if args and args[0].replace("\\", "/").startswith(member + "/"):
            own = [a.replace("\\", "/").removeprefix(member + "/") for a in args]
            return _run([sys.executable, "-m", "pytest", *own], cwd=ROOT / member)[0] == 0
    raise SystemExit(f"--pytest needs a path under one of {', '.join(MEMBERS)} first; got {args}")


def _sync() -> bool:
    import test_stack

    Config.load_test()
    return test_stack.sync()


def _supabase(*args: str) -> bool:
    import test_stack

    Config.load_test()
    return test_stack.run(*args)


def step_pgtap() -> bool:
    return _supabase("test", "db")


def step_migrate() -> bool:
    return _sync() and _supabase("migration", "up")


def step_supabase() -> bool:
    return _sync() and step_pgtap()


def step_android() -> bool:
    # Unset, Gradle takes the newest JDK, which :ui-desktop does not compile with (build-apk.cmd has the same default).
    os.environ.setdefault("JAVA_HOME", r"C:\Program Files\Android\Android Studio\jbr")
    tests = ["testPhoneDebugUnitTest", "testWearDebugUnitTest", ":ui-shared:jvmTest", ":ui-desktop:test"]
    tasks = ["--continue", ":checkKotlin", *tests]  # as step_ruff: a layout failure does not hide the tests' results
    return _run(resolve_exe(["cmd.exe", "/c", r".\gradlew.bat", *tasks]), cwd=ROOT / "clients" / "android")[0] == 0


def step_worker() -> bool:
    tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "worker").glob("*/*.test.mjs"))
    return _run(resolve_exe(["node", "--test", *tests]))[0] == 0


STEPS = [
    ("ruff", step_ruff),
    ("pyright", step_pyright),
    ("pytest", step_pytest),
    ("supabase", step_supabase),
    ("android", step_android),
    ("worker", step_worker),
]


async def _gate(steps: list) -> bool:
    # asyncio.run's own SIGINT handler only cancels the main task while the steps are synchronous: Ctrl+C would not stop
    # the running step, and the cancel would hit the first await of the resume. A KeyboardInterrupt in the step is
    # clean.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return await _steps(steps)
    finally:
        signal.signal(signal.SIGINT, previous)


async def _steps(steps: list) -> bool:
    ok = True
    for name, fn in steps:
        started = time.monotonic()
        try:
            passed = fn()
        except Exception as e:  # noqa: BLE001 - a step that cannot even start is a FAIL, the others still run
            print(f"{name}: {type(e).__name__}: {e}", flush=True)
            passed = False
        ok &= passed
        print(f"{'PASS' if passed else 'FAIL'} {name} ({time.monotonic() - started:.0f}s)", flush=True)
    return ok


def _focused(argv: list[str]) -> list:
    """The steps a focused flag asks for; the full gate with no flag."""
    match argv:
        case ["--pytest", *args]:
            return [("pytest", lambda: _focused_pytest(args))]
        case ["--migrate"]:
            return [("migrate", step_migrate)]
        case ["--pgtap"]:
            return [("pgtap", step_pgtap)]
        case []:
            return STEPS
    raise SystemExit(f"usage: check.py [--pytest ARGS... | --migrate | --pgtap]; got {argv}")


def _pid_alive(pid: int) -> bool:
    """Windows-safe (os.kill(pid, 0) is not): a process that can be opened and has not exited. Access denied = alive."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    proc = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return kernel32.GetLastError() == 5  # ERROR_ACCESS_DENIED: exists, not ours; anything else: gone
    try:
        code = wintypes.DWORD()
        return bool(kernel32.GetExitCodeProcess(proc, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(proc)


def _started(pid: int) -> float | None:
    """When the process with this pid was created (as time.time()); None when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    proc = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return None
    try:
        created, *rest = (wintypes.FILETIME() for _ in range(4))  # then exit, kernel and user time
        if not kernel32.GetProcessTimes(proc, ctypes.byref(created), *(ctypes.byref(t) for t in rest)):
            return None
        ticks = created.dwHighDateTime << 32 | created.dwLowDateTime  # 100 ns since 1601
        return ticks / 1e7 - 11644473600
    finally:
        kernel32.CloseHandle(proc)


def _stale(lock: Path) -> bool:
    """The lock's owner is gone: no process has its pid, or one that started after the lock was written (Windows gives
    a pid out again); a start time that cannot be read counts as the owner's. Unreadable content counts only after
    UNREADABLE_LOCK_SECONDS (a writer may be mid-write)."""
    try:
        pid = int(lock.read_text().strip())
        if not _pid_alive(pid):
            return True
        started = _started(pid)
        return started is not None and started > lock.stat().st_mtime + CLOCK_SLACK_SECONDS
    except ValueError:
        return time.time() - lock.stat().st_mtime > UNREADABLE_LOCK_SECONDS
    except OSError:
        return False


def _take(lock: Path) -> int | None:
    """Create the lock; a stale one is cleared first."""
    for _ in range(2):
        try:
            return os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if not _stale(lock):
                return None
            print(f"The previous check run died and left {lock}: clearing the isolated test lock.")
            lock.unlink(missing_ok=True)
    return None


def main(argv: tuple[str, ...] = (), *, prepare=None) -> int:
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        del os.environ[name]  # a hook in a worktree sets GIT_DIR: a test that runs git would act on this repository
    steps = _focused(list(argv))
    lock = lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = _take(lock)
    except OSError as e:
        print(f"{e} The lock {lock} stays.")
        return 1
    if fd is None:
        print(f"The check gate is already running (or {lock} is unreadable and recent): delete it if nothing runs.")
        return 1
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        if prepare is not None:
            prepare()
        return 0 if asyncio.run(_gate(steps)) else 1
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main(tuple(sys.argv[1:])))
