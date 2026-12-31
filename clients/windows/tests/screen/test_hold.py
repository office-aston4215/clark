import ctypes
import threading

import pytest

from clark.screen.hold import (
    BUTTONS,
    LCONTROL,
    LSHIFT,
    LWIN,
    RCONTROL,
    VK_F23,
    Hold,
    KeyEvent,
    MouseEvent,
    decide,
)


def test_the_owners_blocked_input_is_recorded_not_clarks():
    seen = []
    hold = Hold(on_owner_input=lambda: seen.append(1))
    hold._feed(0x10, True, injected=True)
    assert seen == []
    assert hold._feed(0x10, True, injected=False) == "drop" and seen == [1]


def test_hold_drops_physical_passes_injected():
    assert decide(KeyEvent(0x41, down=True), injected=False) == "drop"
    assert decide(KeyEvent(0x41, down=True), injected=True) == "pass"
    assert decide(MouseEvent(None, down=False), injected=False) == "drop"  # a move or a wheel turn
    assert decide(MouseEvent(None, down=False), injected=True) == "pass"
    assert decide(MouseEvent(0x01, down=True), injected=False) == "drop"
    # a key or button that went down before the hold comes back up: passed, so it does not stick
    assert decide(KeyEvent(0x10, down=False), injected=False) == "pass"
    assert decide(MouseEvent(0x01, down=False), injected=False) == "pass"
    # its up after a dropped down is dropped as well
    assert decide(KeyEvent(0x41, down=False, held=frozenset({0x41})), injected=False) == "drop"

    hold = Hold()
    hold._before = {0x10}  # Shift was down when the hold began: its repeats are dropped, its release passes
    assert [hold._feed(0x10, d, injected=False) for d in (True, True, False)] == ["drop", "drop", "pass"]
    assert [hold._feed(0x10, d, injected=False) for d in (True, False)] == ["drop", "drop"]  # a new press is held


@pytest.mark.parametrize("message", [0x020A, 0x020E])  # WM_MOUSEWHEEL, WM_MOUSEHWHEEL
def test_the_wheel_is_dropped_both_ways_and_clarks_passes(message):
    button, down = BUTTONS.get(message, (None, False))  # as the mouse hook reads it
    assert Hold()._feed(button, down, injected=False, mouse=True) == "drop"
    assert Hold()._feed(button, down, injected=True, mouse=True) == "pass"


def test_copilot_key_takes_back():
    taken = threading.Event()
    hold = Hold()
    hold._on_take_back = taken.set
    seq = [(LWIN, True), (LSHIFT, True), (VK_F23, True), (VK_F23, False), (LSHIFT, False), (LWIN, False)]
    verdicts = [hold._feed(vk, down, injected=False) for vk, down in seq]
    assert verdicts == ["drop", "drop", "take_back", "drop", "drop", "drop"]  # the chord reaches nothing
    assert taken.wait(2)
    # taken back: the owner's input passes at once, before (or without) stop()
    assert hold._feed(0x41, True, injected=False) == "pass" and hold._feed(0x41, False, injected=False) == "pass"
    assert hold._feed(None, False, injected=False, mouse=True) == "pass"
    assert decide(KeyEvent(VK_F23, down=True, held=frozenset({LWIN})), injected=False) == "drop"  # not the chord
    assert decide(KeyEvent(VK_F23, down=True, held=frozenset({LWIN, LSHIFT})), injected=True) == "pass"


def test_the_notice_passes_every_key_but_the_copilot_key():
    order, done = [], threading.Event()
    hold = Hold()
    hold._blocking, hold._ctrl, hold._mask = False, lambda: False, lambda: order.append("mask")
    hold._on_take_back = lambda: (order.append("take_back"), done.set())
    assert [hold._feed(vk, down, injected=False) for vk, down in [(0x41, True), (0x41, False), (LWIN, True)]] == [
        "pass"
    ] * 3
    assert hold._feed(VK_F23, True, injected=False) == "pass"  # not the chord
    assert hold._feed(0x01, True, injected=False, mouse=True) == "pass"
    assert hold._feed(LSHIFT, True, injected=False) == "pass"
    # its repeats and its up reach nothing: the stop key's hook would open a talk
    assert [hold._feed(VK_F23, d, injected=False) for d in (True, True, False)] == ["take_back", "drop", "drop"]
    assert done.wait(2) and order == ["mask", "take_back"]  # Start stays closed
    assert hold._released.is_set()
    # LWin and LShift went down for the system: so do their ups
    assert [hold._feed(vk, False, injected=False) for vk in (LSHIFT, LWIN)] == ["pass", "pass"]


def test_ctrl_copilot_in_the_notice_is_the_stop():
    order, done = [], threading.Event()
    hold = Hold()
    hold._blocking, hold._ctrl, hold._mask = False, lambda: True, lambda: None
    hold._on_stop, hold._on_take_back = lambda: order.append("stop"), lambda: (order.append("take_back"), done.set())
    assert [hold._feed(vk, True, injected=False) for vk in (LCONTROL, LWIN, LSHIFT, VK_F23)][-1] == "stop"
    assert done.wait(2) and order == ["stop", "take_back"]


def test_after_the_notice_input_is_dropped_but_a_key_already_down_comes_up():
    hold = Hold()
    hold._blocking = False
    hold._feed(0x41, True, injected=False)
    hold.block()
    assert [hold._feed(0x41, d, injected=False) for d in (True, False, True)] == ["drop", "pass", "drop"]


def test_take_back_drops_only_the_releases_of_dropped_presses():
    hold = Hold()
    hold._on_take_back = lambda: None
    for vk, down in [(0x41, True), (LWIN, True), (LSHIFT, True), (VK_F23, True)]:
        hold._feed(vk, down, injected=False)
    assert hold._feed(0x41, False, injected=False) == "drop"  # its press was dropped during the hold
    assert hold._feed(0x41, True, injected=False) == "pass"  # a new press after the take-back is the owner's
    assert hold._feed(0x41, False, injected=False) == "pass"


def test_start_never_hangs_and_raises_a_failure(monkeypatch):
    def broken(self, user32, msg):
        raise ctypes.ArgumentError("bad argument")

    monkeypatch.setattr(Hold, "_install", broken)
    hold = Hold()
    with pytest.raises(ctypes.ArgumentError):
        hold.start(lambda: None)  # would wait forever if `ready` were not set on every path
    assert hold._thread is None


def test_hold_ctrl_copilot_is_stop():
    held = frozenset({LWIN, LSHIFT, LCONTROL})
    assert decide(KeyEvent(VK_F23, down=True, held=held), injected=False) == "stop"
    assert decide(KeyEvent(VK_F23, down=True, held=frozenset({LWIN, LSHIFT, RCONTROL})), injected=False) == "stop"
    assert decide(KeyEvent(VK_F23, down=True, held=held), injected=True) == "pass"
    order = []
    done = threading.Event()
    hold = Hold()
    hold._on_stop = lambda: order.append("stop")
    hold._on_take_back = lambda: (order.append("take_back"), done.set())
    seq = [(LCONTROL, True), (LWIN, True), (LSHIFT, True), (VK_F23, True)]
    assert [hold._feed(vk, down, injected=False) for vk, down in seq] == ["drop", "drop", "drop", "stop"]
    assert done.wait(2) and order == ["stop", "take_back"]  # the stop first, then the take-back
    assert hold._feed(0x41, True, injected=False) == "pass"  # taken back at once


def test_failing_stop_still_takes_back():
    done = threading.Event()
    hold = Hold()

    def broken():
        raise RuntimeError("no database")

    hold._on_stop, hold._on_take_back = broken, done.set
    for vk in (LCONTROL, LWIN, LSHIFT, VK_F23):
        hold._feed(vk, True, injected=False)
    assert done.wait(2)


def _chord_after_start(ctrl_live: bool) -> str:
    """Ctrl was already down when the hold began (it is in `_before`); the chord is pressed during the hold."""
    hold = Hold()
    hold._before = {LCONTROL}
    hold._ctrl = lambda: ctrl_live
    hold._on_take_back = lambda: None
    return [hold._feed(vk, True, injected=False) for vk in (LWIN, LSHIFT, VK_F23)][-1]


def test_ctrl_held_before_the_hold_counts_for_the_stop():
    assert _chord_after_start(ctrl_live=True) == "stop"


def test_stale_ctrl_from_before_the_hold_is_only_a_take_back():
    assert _chord_after_start(ctrl_live=False) == "take_back"  # its key-up was missed: the live state says up


def test_owner_key_check_sequence_replayed_in_a_hold():
    """Ctrl pressed during the hold, then the real keyboard's Copilot press: one stop, then the owner's input is
    free."""
    hold = Hold()
    hold._on_stop = hold._on_take_back = lambda: None
    press = [(LWIN, True), (LSHIFT, True), (VK_F23, True), (VK_F23, False), (LSHIFT, False), (LWIN, False)]
    verdicts = [hold._feed(vk, down, injected=False) for vk, down in [(LCONTROL, True), *press]]
    assert verdicts.count("stop") == 1 and verdicts[3] == "stop"
