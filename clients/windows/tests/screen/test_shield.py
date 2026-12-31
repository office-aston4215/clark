"""The shield: what the mouse hook cannot drop (touchpad scroll and zoom, pen, touch) goes to Clark's own window."""

import ctypes
import threading
import time
from ctypes import wintypes

import pytest

from clark.screen import desktop, notice, shield, win32
from clark.screen.hold import LSHIFT, LWIN, VK_F23, Hold


@pytest.fixture
def up(monkeypatch):
    """A shield without a window: `up` is whether it lies over the screen; the clock stands still."""
    s = shield.Shield(lambda: True)
    s.now = 100.0
    monkeypatch.setattr(shield, "_now", lambda: s.now)
    monkeypatch.setattr(s, "_show", lambda: setattr(s, "up", True))
    monkeypatch.setattr(s, "_hide", lambda: setattr(s, "up", False))
    return s


def test_the_owners_touch_raises_it_and_the_quiet_after_lowers_it(up):
    assert not up.up  # until the owner touches something Clark's clicks have nothing in their way
    up.report()
    assert up.up
    up.lower()  # the timer: LINGER_MS without a report
    assert not up.up


def test_it_stays_down_when_the_input_is_the_owners(up):
    up.on_input = lambda: False  # the notice, or taken back
    up.report()
    assert not up.up


def test_clarks_mouse_input_goes_through_while_the_owner_touches(up):
    up.report()
    up.make_way(held=False)
    assert not up.up
    up.report()  # the owner's fingers are still down
    assert not up.up
    up.now += shield.PASS_SECONDS
    up.report()
    assert up.up


def test_it_stays_down_while_clark_holds_a_button(up):
    up.make_way(held=True)
    up.now += 60  # a long press: its release must reach the same window
    up.report()
    assert not up.up
    up.make_way(held=False)
    up.now += shield.PASS_SECONDS
    up.report()
    assert up.up


def test_send_makes_way_for_mouse_input_only(monkeypatch):
    asked = []
    monkeypatch.setattr(shield, "let_through", lambda held=False: asked.append(held))
    monkeypatch.setattr(win32.user32(), "SendInput", lambda n, *a: n)
    down, release = desktop._mouse(desktop.LDOWN), desktop._mouse(desktop.LUP)
    desktop._send(desktop._key(0x41))
    assert asked == []
    desktop._send(down, release)
    desktop._send(desktop._mouse(desktop.WHEEL, data=-120))
    desktop._send(desktop._mouse(desktop.MOVE), down)
    desktop._send(release)
    assert asked == [False, False, True, False]


def test_the_hold_raises_it_only_while_it_blocks():
    seen = []
    hold = Hold(on_owner_input=lambda: seen.append(1))
    hold._on_take_back = lambda: None
    hold._blocking = False
    assert hold._shield.on_input() is False  # the notice: the owner scrolls on
    hold.block()
    assert hold._shield.on_input() is True and len(seen) == 2  # a touch counts as the owner's input
    lowered = []
    hold._shield.lower = lambda: lowered.append(1)
    for vk in (LWIN, LSHIFT, VK_F23):
        hold._feed(vk, True, injected=False)
    assert lowered == [1] and hold._shield.on_input() is False  # taken back: free at once


def test_a_closing_shield_gives_the_touch_reports_back_to_the_listener(monkeypatch):
    calls = []  # Windows keeps one receiver per process: the last one registered
    monkeypatch.setattr(shield, "_register", lambda flags, hwnd: calls.append((flags, hwnd)) or True)
    monkeypatch.setattr(shield, "_listener", None)
    monkeypatch.setattr(win32.user32(), "DestroyWindow", lambda hwnd: True)
    s = shield.Shield(lambda: True)

    def hold():
        s.hwnd = 7
        monkeypatch.setattr(shield, "_current", s)

    shield.listen(5)
    assert calls.pop() == (shield.RIDEV_INPUTSINK, 5)
    hold()
    s.close()
    assert calls.pop() == (shield.RIDEV_INPUTSINK, 5)
    hold()
    shield.listen(6)  # never takes them from an open shield
    assert calls == []
    shield.listen(None)
    assert calls == []
    s.close()
    assert calls.pop() == (shield.RIDEV_REMOVE, None)


# --- the real desktop (owner-run) ---

PT_TOUCH, PT_PEN = 2, 3
WM_POINTERDOWN, WM_POINTERUP = 0x0246, 0x0247


class POINTER_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerType", ctypes.c_int),
        ("pointerId", wintypes.UINT),
        ("frameId", wintypes.UINT),
        ("pointerFlags", wintypes.UINT),
        ("sourceDevice", wintypes.HANDLE),
        ("hwndTarget", wintypes.HWND),
        ("points", wintypes.POINT * 4),
        ("dwTime", wintypes.DWORD),
        ("historyCount", wintypes.UINT),
        ("InputData", ctypes.c_int),
        ("dwKeyStates", wintypes.DWORD),
        ("PerformanceCount", ctypes.c_uint64),
        ("ButtonChangeType", ctypes.c_int),
    ]


class POINTER_TYPE_INFO(ctypes.Structure):
    # POINTER_TOUCH_INFO (the larger one) and POINTER_PEN_INFO both begin with POINTER_INFO; their other fields stay 0
    _fields_ = [("type", ctypes.c_int), ("info", POINTER_INFO), ("rest", ctypes.c_byte * 48)]


class Target:
    """A small window on a thread of its own, standing in for the owner's app: counts what reaches it."""

    def __init__(self):
        self.got: list[int] = []
        ready = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self.thread.start()
        assert ready.wait(5)
        time.sleep(0.5)  # pointer input finds a new window only once it has been drawn

    def _run(self, ready):
        u, inst = win32.user32(), win32.kernel32().GetModuleHandleW(None)
        name = f"ClarkTestTarget{id(self)}"  # a class keeps its first procedure: one class per target

        def proc(h, m, w, p):
            self.got.append(m)
            return u.DefWindowProcW(h, m, w, p)

        self.proc, self.tid = win32.WNDPROC(proc), win32.kernel32().GetCurrentThreadId()
        u.RegisterClassW(ctypes.byref(win32.WNDCLASSW(lpfnWndProc=self.proc, hInstance=inst, lpszClassName=name)))
        with desktop_pixels():
            self.hwnd = u.CreateWindowExW(
                0x08000088, name, "Clark input test", 0x90000000, 60, 60, 300, 300, None, None, inst, None
            )
        ready.set()
        notice._pump()
        u.DestroyWindow(self.hwnd)
        u.UnregisterClassW(name, wintypes.HINSTANCE(inst))

    def count(self, *messages) -> int:
        time.sleep(0.2)
        n = sum(m in messages for m in self.got)
        self.got.clear()
        return n

    def close(self):
        notice._quit(self.tid)
        self.thread.join(5)


def desktop_pixels():
    from clark.screen.capture import physical_pixels

    return physical_pixels()


def _stroke(kind: int) -> None:
    """A pen or finger goes down at the target's middle, moves and lifts. A pen is seen above the screen first."""
    u = win32.user32()
    u.CreateSyntheticPointerDevice.restype = wintypes.HANDLE
    device = wintypes.HANDLE(u.CreateSyntheticPointerDevice(kind, 1, 1))
    assert device.value
    try:
        for step in range(-3 if kind == PT_PEN else 0, 12):
            # hover (in range), down, up, update (in range, in contact)
            flags = 0x20002 if step < 0 else 0x10006 if step == 0 else 0x40000 if step == 11 else 0x20006
            p = POINTER_TYPE_INFO(type=kind)
            p.info.pointerType, p.info.pointerFlags = kind, flags
            p.info.points[0] = wintypes.POINT(210, 180 + 5 * min(max(step, 0), 10))
            assert u.InjectSyntheticPointerInput(device, ctypes.byref(p), 1), ctypes.get_last_error()
            time.sleep(0.02)
    finally:
        u.DestroySyntheticPointerDevice(device)


@pytest.mark.screen
@pytest.mark.parametrize("kind", [PT_PEN, PT_TOUCH])
def test_pen_and_touch_reach_no_app_during_a_hold_and_clarks_click_does(kind):
    pointer = (WM_POINTERDOWN, WM_POINTERUP)
    target, hold, old = Target(), Hold(), wintypes.POINT()
    yours = []  # your own mouse and keys, which can move the pointer off the target between Clark's move and click

    def feed(key, down, injected, mouse=False):  # the shield alone: the hooks do not hold your input during the test
        if not injected:
            yours.append(key)
        return "pass"

    hold._feed = feed
    win32.user32().GetCursorPos(ctypes.byref(old))
    try:
        with desktop_pixels():
            _stroke(kind)
            assert target.count(*pointer) == 2  # without the hold the app gets all of it
            hold.start(lambda: None)
            _stroke(kind)
            first = target.count(*pointer)
            _stroke(kind)
            assert (first, target.count(*pointer)) == (0, 0)
            assert hold._shield.up
            for _ in range(10):  # Clark clicks while the owner touches
                hold._shield.lower()
                win32.user32().SendMessageTimeoutW(hold._shield.hwnd, win32.WM_INPUT, 0, 0, 0, 200, None)
                assert hold._shield.up
                desktop._click_at(210, 210)
                time.sleep(0.2)
            assert target.count(0x0201) == 10, f"{len(yours)} events of your own mouse and keys came during the test"
            hold.stop()
            assert not win32.user32().IsWindowVisible(hold._shield.hwnd or 0)
            _stroke(kind)
            assert target.count(*pointer) == 2  # released: the owner's again
    finally:
        hold.stop()
        win32.user32().SetCursorPos(old)
        target.close()


@pytest.mark.screen
def test_a_touch_counts_as_use_before_during_and_after_a_hold():
    from clark.device.liveness import InputHooks

    owner, hold, target, old = notice.OwnerInput(), Hold(), Target(), wintypes.POINT()
    hold._feed = lambda *a, **k: "pass"
    hold._on_owner_input = owner.seen
    hooks = InputHooks(owner)
    win32.user32().GetCursorPos(ctypes.byref(old))

    def seen() -> bool:
        owner.at = None
        _stroke(PT_TOUCH)
        time.sleep(0.2)
        return owner.at is not None

    try:
        with desktop_pixels():
            hooks.start()
            while hooks._hooks:  # the touch reports alone: a real mouse move must not pass the test
                win32.user32().UnhookWindowsHookEx(hooks._hooks.pop())
            assert seen()
            hold.start(lambda: None)
            assert seen()
            hold.stop()
            assert seen()
            hooks.stop()
            assert not seen()
    finally:
        hold.stop()
        hooks.stop()
        win32.user32().SetCursorPos(old)
        target.close()
