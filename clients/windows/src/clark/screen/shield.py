"""The shield: the part of the input hold for what a low-level mouse hook cannot drop.

`WH_MOUSE_LL` sees mouse messages only. A precision touchpad's scroll and zoom, the pen and the touch screen are pointer
input: Windows gives it straight to the window under it, and dropping the mouse messages made from it changes nothing.
So while the owner touches one of them, one invisible topmost window lies over every monitor and gets that input
instead of the app. (`RegisterPointerInputTarget` would do it without a window, but needs a signed UIAccess program.)

Raw input tells of every touchpad, pen and touch screen report at once, also in the background. The first report raises
the window, `LINGER_MS` without one lowers it: Clark's own clicks are mouse input and must reach the app, so the window
is there only while the owner touches, and `let_through` (called before each of Clark's clicks) takes it away for
`PASS_SECONDS`. The window and its messages belong to the hold's thread; every change is made there.

Not covered: gestures Windows itself takes (three or four fingers on the touchpad, a swipe from the screen's edge), and
what lies above every topmost window (Start, the notification center).
"""

import ctypes
import logging
import time
from collections.abc import Callable
from ctypes import wintypes

from clark.screen import win32
from clark.screen.capture import physical_pixels
from clark.screen.win32 import WM_INPUT, WNDCLASSW, WNDPROC

log = logging.getLogger("clark.screen")

LINGER_MS = 5000  # a pause between two scrolls: the next one finds the window already up
PASS_SECONDS = 0.15  # for the app's thread to take Clark's click before the window may come back
SEND_TIMEOUT_MS = 500  # the hold's thread answers at once; never block Clark's action on it for longer

DIGITIZER, PEN, TOUCH_SCREEN, TOUCHPAD = 0x0D, 0x02, 0x04, 0x05  # HID usage page and usages
RIDEV_REMOVE, RIDEV_INPUTSINK = 0x1, 0x100
WS_POPUP, WS_EX = 0x80000000, 0x08080088  # LAYERED NOACTIVATE TOOLWINDOW TOPMOST: not TRANSPARENT, it must be hit
LWA_ALPHA, WDA_EXCLUDEFROMCAPTURE, HWND_TOPMOST = 0x2, 0x11, -1
SWP_NOACTIVATE, SWP_SHOWWINDOW, SW_HIDE = 0x10, 0x40, 0
WM_TIMER, WM_MAKE_WAY = 0x0113, win32.WM_USER + 1
CLASS = "ClarkShield"


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


_current: "Shield | None" = None  # the open one; a process has one hold at a time
_listener: int | None = None  # the window that gets the touch reports while no shield is open (`listen`)
_now = time.monotonic


class Shield:
    """`open()` and `close()` on the hold's thread, whose message loop dispatches. `on_input` is called for each report
    of the owner's touch and answers whether it is to be kept from the apps."""

    def __init__(self, on_input: Callable[[], bool]):
        self.on_input = on_input
        self.hwnd: int | None = None
        self.up = False
        self._held = False  # Clark holds a mouse button down
        self._pass_until = 0.0

    def open(self) -> None:
        global _current
        user32, module = win32.user32(), win32.kernel32().GetModuleHandleW(None)
        user32.RegisterClassW(ctypes.byref(WNDCLASSW(lpfnWndProc=_proc, hInstance=module, lpszClassName=CLASS)))
        with physical_pixels():
            hwnd = user32.CreateWindowExW(WS_EX, CLASS, "Clark", WS_POPUP, 0, 0, 0, 0, None, None, module, None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd, _current = hwnd, self
        if not user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA):  # 1 of 255: not seen, still hit
            raise ctypes.WinError(ctypes.get_last_error())
        user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        if not _register(RIDEV_INPUTSINK, hwnd):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        global _current
        hwnd, self.hwnd, self.up = self.hwnd, None, False
        if _current is self:
            _current = None
        if hwnd:
            if not _hand_over():
                log.error("shield: the touch reports were not handed back (%s)", ctypes.get_last_error())
            if not win32.user32().DestroyWindow(hwnd):
                log.error("shield: DestroyWindow failed (%s)", ctypes.get_last_error())

    def report(self) -> None:
        """The owner touches the touchpad, the screen or holds the pen over it."""
        if self.on_input() and not self._held and _now() >= self._pass_until:
            self._show()

    def lower(self) -> None:
        if self.up:
            self._hide()

    def make_way(self, held: bool) -> None:
        """Clark is about to send mouse input; `held`: it leaves a button down."""
        self._held, self._pass_until = held, _now() + PASS_SECONDS
        self.lower()

    def _show(self) -> None:
        user32 = win32.user32()
        user32.SetTimer(self.hwnd, 1, LINGER_MS, None)  # starts again with each report
        if not self.up:
            left, top, right, bottom = win32.virtual_screen()  # now: a monitor may have come or gone
            self.up = bool(
                user32.SetWindowPos(
                    self.hwnd, HWND_TOPMOST, left, top, right - left, bottom - top, SWP_NOACTIVATE | SWP_SHOWWINDOW
                )
            )

    def _hide(self) -> None:
        user32 = win32.user32()
        user32.KillTimer(self.hwnd, 1)
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self.up = False


def let_through(held: bool = False) -> None:
    """Before Clark's mouse input, from any thread: returns once no shield is in its way. Nothing without a hold."""
    shield = _current
    if shield and (hwnd := shield.hwnd):
        win32.user32().SendMessageTimeoutW(hwnd, WM_MAKE_WAY, held, 0, 0, SEND_TIMEOUT_MS, None)


def listen(hwnd: int | None) -> bool:
    """`hwnd` gets a WM_INPUT for each touchpad, pen and touch screen report (`device/liveness.py`); None ends it.
    Windows keeps one receiver per process, so an open shield has them and gives them back when it closes."""
    global _listener
    _listener = hwnd
    return True if _current else _hand_over()


def _hand_over() -> bool:
    return _register(RIDEV_INPUTSINK, _listener) if _listener else _register(RIDEV_REMOVE, None)


def _register(flags: int, hwnd: int | None) -> bool:
    devices = (RAWINPUTDEVICE * 3)(*[RAWINPUTDEVICE(DIGITIZER, u, flags, hwnd) for u in (PEN, TOUCH_SCREEN, TOUCHPAD)])
    return bool(win32.user32().RegisterRawInputDevices(devices, 3, ctypes.sizeof(RAWINPUTDEVICE)))


def _window(hwnd, msg, wparam, lparam):
    shield = _current
    if shield and hwnd == shield.hwnd:
        try:
            if msg == WM_INPUT:
                shield.report()
            elif msg == WM_TIMER:
                shield.lower()
            elif msg == WM_MAKE_WAY:
                shield.make_way(bool(wparam))
        except Exception:
            log.exception("shield: a message failed")
    return win32.user32().DefWindowProcW(hwnd, msg, wparam, lparam)


_proc = WNDPROC(_window)  # referenced for the process's life
