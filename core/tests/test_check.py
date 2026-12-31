import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from clark.common import testing

SPEC = importlib.util.spec_from_file_location("check", Path(__file__).parents[2] / "scripts" / "check.py")
check = importlib.util.module_from_spec(SPEC)
sys.modules["check"] = check
SPEC.loader.exec_module(check)


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The lock file of a gate run, in tmp_path."""
    lock = tmp_path / "db-test.lock"
    monkeypatch.setattr(check, "lock_path", lambda: lock)
    return lock


def steps(monkeypatch, *fns):
    monkeypatch.setattr(check, "STEPS", [(f"s{i}", fn) for i, fn in enumerate(fns)])


def test_runs_every_step_after_a_failure(env, monkeypatch, capsys):
    ran = []
    steps(monkeypatch, lambda: ran.append(1) or False, lambda: ran.append(2) or True)
    assert check.main() == 1
    assert ran == [1, 2]
    out = capsys.readouterr().out
    assert "FAIL s0 (" in out and "PASS s1 (" in out
    assert not env.exists()


def test_all_pass_exits_zero(env, monkeypatch):
    steps(monkeypatch, lambda: True)
    assert check.main() == 0


@pytest.mark.parametrize("reason", ["stack does not answer: x", "voice models not in x (setup)"])
def test_a_skip_fails_the_gate(monkeypatch, capsys, reason):
    text = f"SKIPPED [3] tests/conftest.py:84: {reason}\nSKIPPED [2] a.py:1: {reason}"
    monkeypatch.setattr(check, "_run", lambda argv, cwd=None: (0, text if cwd.name == "core" else ""))
    assert check.step_pytest() is False
    assert "5 tests skipped" in capsys.readouterr().out


def test_the_owners_desktop_skip_passes(monkeypatch, request):
    """The reason comes from the real guard, so the two texts cannot drift apart."""
    marks = []
    item = SimpleNamespace(get_closest_marker=lambda name: name == "screen", add_marker=marks.append)
    monkeypatch.delenv("CLARK_SCREEN_TESTS", raising=False)
    testing.pytest_collection_modifyitems(request.config, [item])
    text = f"SKIPPED [1] x.py:1: {marks[0].kwargs['reason']}\r\n"
    monkeypatch.setattr(check, "_run", lambda argv, cwd=None: (0, text))
    assert check.step_pytest() is True


def test_interrupt_unlocks(env, monkeypatch):
    def boom():
        raise KeyboardInterrupt

    steps(monkeypatch, boom)
    with pytest.raises(KeyboardInterrupt):
        check.main()
    assert not env.exists()


def test_dead_owner_lock_is_replaced(env, monkeypatch, capsys):
    env.write_text("4242")
    monkeypatch.setattr(check, "_pid_alive", lambda pid: pid != 4242)
    seen = []
    steps(monkeypatch, lambda: seen.append(env.read_text()) or True)
    assert check.main() == 0
    assert seen == [str(check.os.getpid())] and not env.exists()
    assert "died" in capsys.readouterr().out


def test_live_owner_is_refused(env, monkeypatch):
    env.write_text("4242")
    monkeypatch.setattr(check, "_pid_alive", lambda pid: True)
    steps(monkeypatch, lambda: pytest.fail("must not run"))
    assert check.main() == 1
    assert env.read_text() == "4242"


def test_a_pid_given_to_a_later_process_does_not_hold_the_lock(env, monkeypatch, capsys):
    """Windows reuses pids: a lock left by a run that died (a reboot) must not wait for whoever has its pid now."""
    env.write_text(str(check.os.getpid()))  # a live process, started long after this lock was written
    old = check._started(check.os.getpid()) - 2 * check.CLOCK_SLACK_SECONDS
    check.os.utime(env, (old, old))
    steps(monkeypatch, lambda: True)
    assert check.main() == 0 and not env.exists()
    assert "died" in capsys.readouterr().out


@pytest.mark.parametrize("written", ["just now", "at its start", "a little before its start"])
def test_the_real_owner_keeps_its_lock(env, monkeypatch, written):
    """The owner started before it wrote the lock; a clock set back meanwhile must not cost it the lock either."""
    env.write_text(str(check.os.getpid()))
    if written != "just now":
        at = check._started(check.os.getpid()) - (check.CLOCK_SLACK_SECONDS / 2 if "before" in written else 0)
        check.os.utime(env, (at, at))
    steps(monkeypatch, lambda: pytest.fail("must not run"))
    assert check.main() == 1
    assert env.read_text() == str(check.os.getpid())


def test_an_unknown_start_time_keeps_the_lock(env, monkeypatch):
    env.write_text(str(check.os.getpid()))
    check.os.utime(env, (1, 1))
    monkeypatch.setattr(check, "_started", lambda pid: None)
    steps(monkeypatch, lambda: pytest.fail("must not run"))
    assert check.main() == 1 and env.exists()


def test_started_reads_the_process_creation_time():
    before = check.time.time()
    child = check.subprocess.Popen([sys.executable, "-c", "input()"], stdin=check.subprocess.PIPE)
    try:
        assert before - 1 <= check._started(child.pid) <= check.time.time() + 1
    finally:
        child.communicate(b"\n")
    assert check._started(0) is None  # a pid that cannot be opened


def test_garbage_lock_is_stale_only_when_old(env, monkeypatch):
    env.write_text("garbage")
    steps(monkeypatch, lambda: pytest.fail("must not run"))
    assert check.main() == 1 and env.read_text() == "garbage"
    old = check.time.time() - check.UNREADABLE_LOCK_SECONDS - 60
    check.os.utime(env, (old, old))
    steps(monkeypatch, lambda: True)
    assert check.main() == 0 and not env.exists()


def test_pid_alive_sees_this_process_and_a_gone_one():
    assert check._pid_alive(check.os.getpid())
    gone = check.subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    assert not check._pid_alive(gone.pid)


def test_a_raising_step_is_a_fail_and_the_rest_run(env, monkeypatch, capsys):
    ran = []

    def broken():
        raise FileNotFoundError("node was not found")

    steps(monkeypatch, broken, lambda: ran.append(2) or True)
    assert check.main() == 1
    out = capsys.readouterr().out
    assert "FAIL s0 (" in out and "PASS s1 (" in out and ran == [2]
    assert not env.exists()


def test_focused_pytest_runs_only_pytest_under_the_lock(env, monkeypatch):
    seen = []

    def fake_run(argv, cwd=None, input=None):
        seen.append((argv, env.exists()))
        return 0, ""

    monkeypatch.setattr(check, "_run", fake_run)
    steps(monkeypatch, lambda: pytest.fail("the full gate must not run"))
    assert check.main(["--pytest", "core/tests/x.py", "-q"]) == 0
    ((argv, locked),) = seen
    assert argv[-3:] == ["pytest", "tests/x.py", "-q"] and locked
    assert not env.exists()


def test_focused_pytest_fails_when_pytest_fails(env, monkeypatch):
    monkeypatch.setattr(check, "_run", lambda argv, cwd=None, input=None: (1, ""))
    assert check.main(["--pytest", "core/tests/x.py"]) == 1


def test_sigint_is_a_keyboard_interrupt_during_the_steps(env, monkeypatch):
    import signal

    seen = []
    steps(monkeypatch, lambda: seen.append(signal.getsignal(signal.SIGINT)) or True)
    before = signal.getsignal(signal.SIGINT)
    check.main()
    assert seen == [signal.default_int_handler] and signal.getsignal(signal.SIGINT) is before


def test_the_gradle_step_runs_the_shared_and_desktop_ui_tests(monkeypatch):
    ran = []
    monkeypatch.setattr(check, "_run", lambda argv, cwd=None: ran.append(argv) or (0, ""))
    monkeypatch.setenv("JAVA_HOME", "")  # so that the teardown also undoes what step_android sets
    monkeypatch.delenv("JAVA_HOME")
    assert check.step_android() is True
    (argv,) = ran  # one Gradle start for the layout check and all four
    assert argv[-6:-4] == ["--continue", ":checkKotlin"]
    assert argv[-4:] == ["testPhoneDebugUnitTest", "testWearDebugUnitTest", ":ui-shared:jvmTest", ":ui-desktop:test"]
    assert check.os.environ["JAVA_HOME"] == r"C:\Program Files\Android\Android Studio\jbr"
    monkeypatch.setenv("JAVA_HOME", "own-jdk")
    check.step_android()
    assert check.os.environ["JAVA_HOME"] == "own-jdk"
