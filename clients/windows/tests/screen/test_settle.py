import logging
import sys
import time
from types import SimpleNamespace

import pytest

from clark.protocol.contracts import Action
from clark.screen import settle
from clark.screen.settle import Settler


class Clock:
    """A fake clock; `sleep` advances it and fires the events scheduled for that moment."""

    def __init__(self):
        self.now, self.slept, self.at = 0.0, 0.0, {}  # at: time (s) -> callback

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept += s
        self.now += s
        for t in sorted(self.at):
            if t <= self.now:
                self.at.pop(t)()


def make(clock, hwnd=None, register=None):
    hwnd = hwnd if hwnd is not None else [1]
    return Settler(
        clock=clock, sleep=clock.sleep, foreground=lambda: hwnd[0], register=register or (lambda s, h: lambda: None)
    )


def chatter(c, s):
    """An event every 100 ms from 50 ms on: never 150 ms of quiet."""

    def fire():
        s.event()
        c.at[c.now + 0.1] = fire

    c.at[0.05] = fire


def test_quiet_after_150ms():
    c = Clock()
    assert make(c).wait(150, 1000) is True
    assert 0.15 <= c.now < 0.2


def test_gives_up_at_1s():
    c = Clock()
    s = make(c)
    chatter(c, s)
    assert s.wait(settle.SETTLE_QUIET_MS, settle.SETTLE_MAX_MS) is False
    assert 1.0 <= c.now < 1.05


def test_quiet_counts_from_the_last_event():
    c = Clock()
    s = make(c)
    c.at[0.1] = s.event
    assert s.wait(150, 1000) is True
    assert 0.25 <= c.now < 0.3


def test_final_waits_300_quiet_max_2s():
    assert (settle.SETTLE_FINAL_QUIET_MS, settle.SETTLE_FINAL_MAX_MS) == (300, 2000)
    c = Clock()
    s = make(c)
    chatter(c, s)
    assert s.wait(settle.SETTLE_FINAL_QUIET_MS, settle.SETTLE_FINAL_MAX_MS) is False
    assert 2.0 <= c.now < 2.05


def test_reregisters_on_foreground_change():
    c, hwnd, log = Clock(), [1], []

    def register(s, h):
        log.append(("add", h))
        return lambda: log.append(("remove", h))

    s = make(c, hwnd, register)
    s.wait(150, 1000)
    s.wait(150, 1000)  # same window: nothing new
    hwnd[0] = 2
    s.wait(150, 1000)
    assert log == [("add", 1), ("remove", 1), ("add", 2)]
    s.close()
    assert log[-1] == ("remove", 2)


def test_handler_failure_sleeps_max_and_logs_once(caplog):
    c = Clock()

    def boom(s, h):
        raise OSError("no UIA")

    s = make(c, register=boom)
    with caplog.at_level(logging.WARNING, logger="clark.screen"):
        assert s.wait(150, 1000) is False
        assert s.wait(150, 1000) is False
    assert c.slept == pytest.approx(2.0)
    assert len([r for r in caplog.records if "settle" in r.message]) == 1


def test_end_session_during_wait_leaves_no_registration():
    c, log = Clock(), []

    def register(s, h):
        log.append(("add", h))
        return lambda: log.append(("remove", h))

    s = make(c, register=register)
    c.at[0.05] = s.stop  # the session ends (release thread) while the screen thread waits
    assert s.wait(150, 1000) is False
    assert c.now < 0.2  # cut short, not 1 s
    s.close()  # the screen thread's closer, after its action
    s.close()  # a second close takes nothing twice
    assert s.wait(150, 1000) is False  # a later wait neither registers nor sleeps
    assert log == [("add", 1), ("remove", 1)]


def test_wait_never_passes_its_max_even_with_slow_registration():
    c = Clock()

    def slow(s, h):
        c.now += 0.9  # registration eats most of the budget
        return lambda: None

    make(c, register=slow).wait(150, 1000)
    assert c.now < 1.05
    c2 = Clock()

    def very_slow(s, h):
        c2.now += 5
        return lambda: None

    make(c2, register=very_slow).wait(150, 1000)
    assert c2.now == 5  # nothing slept on top of the registration


def test_failed_registration_is_retried_and_warns_once(caplog):
    c, calls = Clock(), []

    def flaky(s, h):
        calls.append(h)
        if len(calls) < 3:
            raise OSError("not ready")
        return lambda: None

    s = make(c, register=flaky)
    with caplog.at_level(logging.WARNING, logger="clark.screen"):
        assert s.wait(150, 1000) is False
        assert s.wait(150, 1000) is False
        assert s.wait(150, 1000) is True  # the third try registers
    assert calls == [1, 1, 1]
    assert len([r for r in caplog.records if "settle" in r.message]) == 1


def test_no_foreground_window_waits_the_quiet_time_only():
    c, calls = Clock(), []
    s = make(c, [0], lambda s, h: calls.append(h) or (lambda: None))
    assert s.wait(150, 1000) is True
    assert calls == [] and c.now < 0.2


@pytest.mark.screen
def test_real_settle_returns_well_below_its_maximum_after_typing_in_notepad():
    """Real event delivery: typing into Notepad changes its tree, then the screen is quiet again in about 150 ms."""
    import subprocess

    from clark.protocol.contracts import Action
    from clark.screen import uia
    from clark.screen.desktop import WindowsDesktop

    proc = subprocess.Popen(["notepad.exe"])
    try:
        deadline = time.monotonic() + 15
        while uia.foreground_app() != "notepad" and time.monotonic() < deadline:
            time.sleep(0.2)
        assert uia.foreground_app() == "notepad", "Notepad did not come to the front"
        time.sleep(1)
        desk = WindowsDesktop()
        desk.settle(False)  # registers on Notepad
        settler = desk._settler
        assert settler is not None
        settler._last = float("-inf")  # only the typing's events count below
        desk.perform(None, Action(op="type", text="clark settle check"))
        t0 = time.monotonic()
        desk.settle(False)
        took = time.monotonic() - t0
        settler.close()  # on this thread: it registered the handlers
        assert settler._last > float("-inf"), "typing brought no UI event"  # without any, settle is quiet at once
        assert took < 0.6, f"settle took {took:.2f} s: no handlers, or the screen never went quiet (the maximum is 1 s)"
    finally:
        proc.terminate()


@pytest.mark.screen
def test_real_registration_on_the_foreground_window():
    """Registers the real structure and property handlers on the owner's foreground window, then removes them."""
    import ctypes

    hwnd = ctypes.windll.user32.GetForegroundWindow()
    assert hwnd
    settle.uia_handlers(Settler(), hwnd)()


CALLBACK = """
import ctypes
from comtypes.automation import VARIANT
from clark.screen.settle import disown

def handler(value):
    disown(value)
    return 0

callback = ctypes.WINFUNCTYPE(ctypes.c_long, VARIANT)(handler)
owned = [VARIANT("a Name the COM caller still owns %d " % i * 20) for i in range(50)]
for value in owned:
    callback(value)
del owned  # the caller frees its BSTRs: the second free when the callback's copies freed them too
"""


def test_property_event_value_is_not_freed_twice():
    """A VARIANT passed by value into a callback is a copy that comtypes clears when it is collected: without
    `disown` the caller's BSTR is freed twice and the process dies of heap corruption."""
    import subprocess

    done = subprocess.run([sys.executable, "-c", CALLBACK], check=False, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode(errors="replace")


def test_a_wait_again_counts_the_quiet_already_seen():
    c, hwnd = Clock(), [1]
    s = make(c, hwnd)
    assert s.wait(150, 1000) is True
    assert s.wait(300, 2000, again=True) is True
    assert 0.3 <= c.now < 0.35  # not 150 + 300
    c.now += 1  # an event since then still counts
    s.event()
    began = c.now
    assert s.wait(300, 2000, again=True) is True
    assert 0.3 <= c.now - began < 0.35
    hwnd[0] = 2  # nobody watched this window before: no credit
    began = c.now
    assert s.wait(300, 2000, again=True) is True
    assert 0.3 <= c.now - began < 0.35


def test_an_action_between_two_settles_ends_the_credit(monkeypatch):
    from clark.screen import desktop
    from clark.screen.act import WindowRefused

    waits = []
    d = desktop.WindowsDesktop.__new__(desktop.WindowsDesktop)
    d._settler = SimpleNamespace(wait=lambda quiet, most, again: waits.append(again))
    monkeypatch.setattr(desktop.shield, "let_through", lambda *a, **k: None)

    def refuse(node, action):
        raise WindowRefused("stop here: no input is sent")

    monkeypatch.setattr(d, "_refuse_own", refuse)
    d.settle(False)
    d.settle(True)
    with pytest.raises(WindowRefused):  # an action that failed half way may have changed the screen
        d.perform(None, Action(op="key", keys="enter"))
    d.settle(True)
    assert waits == [False, True, False]
