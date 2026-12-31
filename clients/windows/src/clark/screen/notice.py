"""What the owner sees of Clark taking this computer: the 3 s notice when the computer is in use,
and the in-control border (D-CV) from the start of control to its end.

The border is four red strips `BORDER_DIP` logical pixels wide per monitor (one per edge, scaled by that monitor's
DPI), each a topmost, click-through, no-activate layered tool window, excluded from screen capture. Strips instead of
one full-monitor window: no color key and no painting (the class brush draws them), and no window covering the whole
monitor that Windows could take for a full-screen app. The windows live on a thread of their own with a message loop.
Constants are from the Windows SDK headers (WinUser.h, wingdi.h).
"""

import asyncio
import ctypes
import logging
import threading
from collections.abc import Awaitable, Callable
from ctypes import wintypes
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Self

from windows_toasts import InteractableWindowsToaster, Toast

from clark.protocol.device import NOTICE_SECONDS
from clark.protocol.liveness import IN_USE_INPUT_SECONDS
from clark.screen import win32
from clark.screen.capture import physical_pixels
from clark.screen.state import Watcher, session_locked
from clark.screen.win32 import APP_ID, TOAST_GROUP, WNDCLASSW, WNDPROC, Rect

log = logging.getLogger("clark.screen")

# M2: a medium-integrity low-level hook may not see input while an elevated window has focus, so the owner typing in one
# can look idle; the owner checks this after the merge.
NOTICE_TAG = "control"
SCREEN_WAIT_SECONDS = 2  # the first display state from the watcher; unknown after that counts as in use
BORDER_DIP = 4  # D-CV (amended): logical pixels, scaled by each monitor's DPI
USER_DEFAULT_DPI, MDT_EFFECTIVE_DPI = 96, 0  # WinUser.h, ShellScalingApi.h

WS_POPUP = 0x80000000
# LAYERED TRANSPARENT TOOLWINDOW NOACTIVATE TOPMOST
WS_EX = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000 | 0x00000008
LWA_ALPHA, WDA_EXCLUDEFROMCAPTURE, SW_SHOWNOACTIVATE = 0x2, 0x11, 4
BORDER_COLOR = 0x000000FF  # RGB(255, 0, 0) as a COLORREF (0x00BBGGRR): red until the UI design (D-CV, owner)


# The Clark app's card (`clark.device.overlay.control_notice`): shows the notice and returns the seconds it did not
# cover. Every process that takes control sets it at its start (the device app and `computer-use`). None: the toast
# alone.
card: Callable[[float, str | None], Awaitable[float]] | None = None


async def notice(seconds: float = NOTICE_SECONDS, toaster=None, purpose: str | None = None) -> None:
    """Show the notice, with what the control is for, for `seconds`, then take it away: the overlay app's card while the
    app confirms it on screen, the toast for whatever time the card did not cover. A toast that cannot be shown raises:
    no control without a notice."""
    if card is not None:
        seconds = await card(seconds, purpose)
        if seconds <= 0:
            return
    toaster = toaster or InteractableWindowsToaster("Clark", APP_ID)
    left = max(1, round(seconds))
    text = f"Clark will use this computer in {left} second{'' if left == 1 else 's'}"
    toaster.show_toast(
        Toast(
            [text, *([purpose] if purpose else []), "Press Copilot to take back control"],
            tag=NOTICE_TAG,
            group=TOAST_GROUP,
        )
    )
    try:
        await asyncio.sleep(seconds)
    finally:
        try:
            toaster.remove_toast(Toast(tag=NOTICE_TAG, group=TOAST_GROUP))
        except OSError:
            log.exception("notice: the toast could not be removed")


_screen: dict = {}
_screen_reported = threading.Event()
_watcher: Watcher | None = None


def start_watcher(on_change: Callable[[dict], None] | None = None) -> None:
    """Start this process's one `Watcher` (its window class is registered once). The device app starts it with its own
    `on_change`; elsewhere (computer-use) `_screen_on` does on first use."""
    global _watcher

    def changed(fields: dict) -> None:
        if "screen_on" in fields:
            _screen["on"] = fields["screen_on"]
            _screen_reported.set()
        if on_change:
            on_change(fields)

    _watcher = Watcher(changed)
    _watcher.start()


def _screen_on() -> bool | None:
    """The console display state from `state.py`'s watcher (`start_watcher`)."""
    if _watcher is None:
        start_watcher()
    _screen_reported.wait(SCREEN_WAIT_SECONDS)
    return _screen.get("on")


def _now() -> datetime:
    return datetime.now(UTC)


def idle_ms(now_tick: int, last_tick: int) -> int:
    """Milliseconds since `last_tick`, both 32-bit tick counts (`LASTINPUTINFO.dwTime`, `GetTickCount`): the
    subtraction is modulo 2**32, so a wrap (49.7 days of uptime) is harmless."""
    return (now_tick - last_tick) & 0xFFFFFFFF


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _system_input() -> datetime | None:
    """`GetLastInputInfo`: the fallback when no hook runs. It also counts Clark's own `SendInput` events, which errs
    toward "in use" (the owner gets the notice). None when the call fails."""
    info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if not win32.user32().GetLastInputInfo(ctypes.byref(info)):
        return None
    ago = idle_ms(win32.kernel32().GetTickCount(), info.dwTime)
    return _now() - timedelta(milliseconds=ago)


class OwnerInput:
    """The owner's last keyboard, mouse, touchpad, pen or touch input. The device app's hooks
    (`device/liveness.py`) record it here and never count Clark's injected input; without them (another process, or the
    hooks failed) `GetLastInputInfo` answers."""

    def __init__(self):
        self.at: datetime | None = None
        self.hooked = False

    def hooks_started(self) -> None:
        """Input before the hooks is unknown, so their start counts as input (in use, never surprises)."""
        self.at, self.hooked = _now(), True

    def hooks_stopped(self) -> None:
        self.hooked = False

    def seen(self) -> None:
        self.at = _now()

    def last(self) -> datetime | None:
        """When the owner last used the computer; None when unknown."""
        return self.at if self.hooked else _system_input()


def in_use(owner: OwnerInput) -> bool:
    """Screen on, session unlocked, and owner input within `IN_USE_INPUT_SECONDS` (D-J). Unknown counts as in use,
    so the owner is never surprised."""
    if _screen_on() is False or session_locked() is True:
        return False
    last = owner.last()
    return last is None or _now() - last <= timedelta(seconds=IN_USE_INPUT_SECONDS)


def thickness(dpi: int) -> int:
    """The border's width in physical pixels on a monitor of `dpi`: `BORDER_DIP` logical pixels (96 dpi = 1:1)."""
    return max(1, round(BORDER_DIP * dpi / USER_DEFAULT_DPI))


def strips(rect: Rect, px: int) -> list[Rect]:
    """A monitor's four edge strips `px` wide: top, bottom, left, right (left, top, right, bottom each)."""
    left, top, right, bottom = rect
    return [
        (left, top, right, top + px),
        (left, bottom - px, right, bottom),
        (left, top, left + px, bottom),
        (right - px, top, right, bottom),
    ]


_procs: list = []  # the window procedures, referenced for the process's life


@cache
def _register(name: str, color: int) -> str:
    """Registers a window class once per process: a solid brush of `color` (COLORREF) paints it, the default window
    procedure. The brush is the class's for the process's life."""
    user32 = win32.user32()
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.CreateSolidBrush.argtypes, gdi32.CreateSolidBrush.restype = [wintypes.COLORREF], wintypes.HBRUSH
    brush = gdi32.CreateSolidBrush(color)
    if not brush:
        raise ctypes.WinError(ctypes.get_last_error())
    proc = WNDPROC(lambda h, m, w, p: user32.DefWindowProcW(h, m, w, p))
    _procs.append(proc)
    cls = WNDCLASSW(
        lpfnWndProc=proc, hInstance=win32.kernel32().GetModuleHandleW(None), hbrBackground=brush, lpszClassName=name
    )
    if not user32.RegisterClassW(ctypes.byref(cls)):
        raise ctypes.WinError(ctypes.get_last_error())
    return name


def window(cls: str, rect: Rect, uncaptured: bool = False) -> int:
    """A shown topmost, click-through, no-activate, opaque layered tool window of class `cls` over `rect`;
    `uncaptured` leaves it out of screen capture from before it is first shown."""
    user32 = win32.user32()
    left, top, right, bottom = rect
    hwnd = user32.CreateWindowExW(
        WS_EX,
        cls,
        "Clark",
        WS_POPUP,
        left,
        top,
        right - left,
        bottom - top,
        None,
        None,
        win32.kernel32().GetModuleHandleW(None),
        None,
    )
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    if not user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA):  # a layered window shows only once set
        error = ctypes.WinError(ctypes.get_last_error())
        user32.DestroyWindow(hwnd)
        raise error
    if uncaptured and not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        log.error("border: SetWindowDisplayAffinity failed (%s); it shows in screenshots", ctypes.get_last_error())
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    return hwnd


@cache
def _shcore():
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    shcore.GetDpiForMonitor.argtypes = [
        wintypes.HMONITOR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT),
    ]
    shcore.GetDpiForMonitor.restype = ctypes.c_long  # HRESULT
    return shcore


_dpi_failed = False  # logged once per process


def _dpi(monitor: int) -> int:
    """A monitor's effective DPI; 96 on any failure (shcore missing, a failing HRESULT), so the border still shows
    (`BORDER_DIP` physical px instead of scaled)."""
    global _dpi_failed
    try:
        x, y = wintypes.UINT(), wintypes.UINT()
        hr = _shcore().GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, ctypes.byref(x), ctypes.byref(y))
        if hr == 0 and x.value:
            return x.value
        reason = f"HRESULT {hr & 0xFFFFFFFF:#x}"
    except Exception as e:  # noqa: BLE001 - any failure here only costs the scaling
        reason = repr(e)
    if not _dpi_failed:
        _dpi_failed = True
        log.error("border: GetDpiForMonitor failed (%s); using %s dpi", reason, USER_DEFAULT_DPI)
    return USER_DEFAULT_DPI


_work_failed = False  # logged once per process


def _work_area(work: Rect | None, rect: Rect) -> Rect:
    """A monitor's work area (the screen without the taskbar), so the border is not hidden under it; the monitor
    rectangle `rect` if Windows will not say."""
    global _work_failed
    if work is not None:
        l, t, r, b = rect
        if l <= work[0] < work[2] <= r and t <= work[1] < work[3] <= b:  # non-empty and inside the monitor
            return work
        reason = f"work area {work} is empty or outside {rect}"
    else:
        reason = "GetMonitorInfoW failed"
    if not _work_failed:
        _work_failed = True
        log.error("border: %s; using the whole monitor", reason)
    return rect


def _monitors() -> list[tuple[Rect, int]]:
    """Each monitor's work area (above the taskbar) and effective DPI. Call it per-monitor DPI aware
    (`physical_pixels`): the rectangle is then in physical pixels and the DPI is the monitor's own (an unaware
    caller gets 96)."""
    return [(_work_area(m.work, m.rect), _dpi(m.handle)) for m in win32.monitors()]


def _create(rect: Rect) -> int:
    return window(_register("ClarkBorder", BORDER_COLOR), rect, uncaptured=True)


def _destroy(hwnd: int) -> None:
    if not win32.user32().DestroyWindow(hwnd):
        log.error("border: DestroyWindow failed (%s)", ctypes.get_last_error())


def _thread_id() -> int:
    return win32.kernel32().GetCurrentThreadId()


def _pump() -> None:
    user32, msg = win32.user32(), wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def _quit(tid: int) -> None:
    win32.user32().PostThreadMessageW(tid, win32.WM_QUIT, 0, 0)


class Border:
    """`show()` returns once the strips are up; `hide()` takes them down. Both may be called any number of times;
    also a context manager (`with Border():` hides on every exit)."""

    def __init__(self):
        self._thread: threading.Thread | None = None
        self._tid = 0
        self.hwnds: list[int] = []
        self._failed = False

    def show(self) -> None:
        if self._thread:
            return
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="clark-border", daemon=True)
        self._thread.start()
        ready.wait()
        if self._failed or not self.hwnds:  # a border that is not up is an error, never a quiet session without one
            self.hide()
            raise RuntimeError("the control border could not be shown")

    def alive(self) -> bool:
        """The border thread runs and its strips are up."""
        return bool(self._thread and self._thread.is_alive() and self.hwnds)

    def hide(self) -> None:
        thread, self._thread = self._thread, None
        if thread:
            _quit(self._tid)
            thread.join(5)

    def __enter__(self) -> Self:
        self.show()
        return self

    def __exit__(self, *exc) -> None:
        self.hide()

    def _rects(self, rect: Rect, dpi: int) -> list[Rect]:
        return strips(rect, thickness(dpi))

    def _make(self, rect: Rect) -> int:
        return _create(rect)

    def _run(self, ready: threading.Event) -> None:
        self.hwnds = []  # the windows shown now (read by the owner check)
        self._failed = False
        try:
            with physical_pixels():  # windows made here are per-monitor aware: strips in physical pixels
                self._tid = _thread_id()
                for monitor, dpi in _monitors():
                    for rect in self._rects(monitor, dpi):
                        self.hwnds.append(self._make(rect))
                ready.set()  # the windows made this thread's message queue: hide()'s WM_QUIT reaches it
                _pump()
        except Exception:
            log.exception("border: could not be shown")
            self._failed = True
        finally:
            ready.set()
            hwnds, self.hwnds = self.hwnds, []
            for h in hwnds:
                _destroy(h)
