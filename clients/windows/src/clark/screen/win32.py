"""The user32 and kernel32 bindings the screen stack and the device app share: one object of each with every function's
types set (a handle is pointer-sized), the window-class and hook types, MONITORINFO, the monitor walk, the
visible-window walk, and the process and program of a window. Constants are from the Windows SDK headers (WinUser.h,
windef.h, winnt.h)."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache
from pathlib import PureWindowsPath

Rect = tuple[int, int, int, int]  # left, top, right, bottom in virtual-screen pixels
APP_ID = "Clark.Device"  # the AUMID every Clark toast is shown under (registered by `python -m clark.device signin`)
TOAST_GROUP = "clark"
MONITORINFOF_PRIMARY = 1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
GA_ROOT = 2
WM_CLOSE, WM_QUIT, WM_INPUT, WM_USER = 0x0010, 0x0012, 0x00FF, 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


@cache
def user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    h, i, b, uint, msg = wintypes.HWND, ctypes.c_int, wintypes.BOOL, wintypes.UINT, ctypes.POINTER(wintypes.MSG)
    wl = [wintypes.WPARAM, wintypes.LPARAM]
    for name, args, res in (
        # windows
        ("GetForegroundWindow", [], h),
        ("SetForegroundWindow", [h], b),
        ("ShowWindow", [h, i], b),
        ("IsIconic", [h], b),
        ("IsZoomed", [h], b),
        ("IsWindowVisible", [h], b),
        ("GetWindowRect", [h, ctypes.POINTER(wintypes.RECT)], b),
        ("SetWindowPos", [h, h, i, i, i, i, uint], b),
        ("GetWindowThreadProcessId", [h, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("EnumWindows", [WNDENUMPROC, wintypes.LPARAM], b),
        ("DestroyWindow", [h], b),
        ("GetClassNameW", [h, wintypes.LPWSTR, i], i),
        ("GetWindowTextW", [h, wintypes.LPWSTR, i], i),
        ("FindWindowW", [wintypes.LPCWSTR, wintypes.LPCWSTR], h),
        ("WindowFromPoint", [wintypes.POINT], h),
        ("GetAncestor", [h, uint], h),
        (
            "CreateWindowExW",
            [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                i,
                i,
                i,
                i,
                h,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ],
            h,
        ),
        ("RegisterClassW", [ctypes.POINTER(WNDCLASSW)], wintypes.ATOM),
        ("DefWindowProcW", [h, uint, *wl], LRESULT),
        ("SetLayeredWindowAttributes", [h, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD], b),
        ("SetWindowDisplayAffinity", [h, wintypes.DWORD], b),
        ("RegisterPowerSettingNotification", [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD], wintypes.HANDLE),
        # messages and hooks
        ("PostMessageW", [h, uint, *wl], b),
        ("PostThreadMessageW", [wintypes.DWORD, uint, *wl], b),
        ("GetMessageW", [msg, h, uint, uint], b),
        ("PeekMessageW", [msg, h, uint, uint, uint], b),
        ("TranslateMessage", [msg], b),
        ("DispatchMessageW", [msg], LRESULT),
        ("SetWindowsHookExW", [i, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD], wintypes.HHOOK),
        ("CallNextHookEx", [wintypes.HHOOK, i, *wl], LRESULT),
        ("UnhookWindowsHookEx", [wintypes.HHOOK], b),
        ("SetTimer", [h, ctypes.c_size_t, uint, ctypes.c_void_p], ctypes.c_size_t),
        ("KillTimer", [h, ctypes.c_size_t], b),
        ("SendMessageTimeoutW", [h, uint, *wl, uint, uint, ctypes.c_void_p], LRESULT),
        # input
        ("RegisterRawInputDevices", [ctypes.c_void_p, uint, uint], b),
        ("GetAsyncKeyState", [i], ctypes.c_short),
        ("VkKeyScanW", [ctypes.c_ushort], ctypes.c_short),
        ("SendInput", [uint, ctypes.c_void_p, i], uint),
        ("GetCursorPos", [ctypes.POINTER(wintypes.POINT)], b),
        ("GetLastInputInfo", [ctypes.c_void_p], b),
        # monitors and pixels
        ("GetSystemMetrics", [i], i),
        ("MonitorFromWindow", [h, wintypes.DWORD], wintypes.HMONITOR),
        ("GetMonitorInfoW", [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)], b),
        ("EnumDisplayMonitors", [wintypes.HDC, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM], b),
        ("SetThreadDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p),
        ("SetProcessDpiAwarenessContext", [ctypes.c_void_p], b),
        ("GetDC", [h], wintypes.HDC),
        ("ReleaseDC", [h, wintypes.HDC], i),
    ):
        f = getattr(u, name)
        f.argtypes, f.restype = args, res
    return u


@cache
def kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, b = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    for name, args, res in (
        ("GetModuleHandleW", [wintypes.LPCWSTR], wintypes.HMODULE),
        ("GetCurrentThreadId", [], dword),
        ("GetCurrentProcess", [], handle),
        ("OpenProcess", [dword, b, dword], handle),
        ("CloseHandle", [handle], b),
        ("QueryFullProcessImageNameW", [handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword)], b),
        (
            "ReadProcessMemory",
            [handle, wintypes.LPCVOID, wintypes.LPVOID, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)],
            b,
        ),
        ("GetTickCount", [], dword),
        ("GetSystemPowerStatus", [ctypes.c_void_p], b),
    ):
        f = getattr(k, name)
        f.argtypes, f.restype = args, res
    return k


@dataclass(frozen=True)
class Monitor:
    handle: int
    rect: Rect
    work: Rect | None  # the work area (without the taskbar); None when GetMonitorInfoW failed
    primary: bool


def _rect(r: wintypes.RECT) -> Rect:
    return r.left, r.top, r.right, r.bottom


def monitor_info(handle) -> tuple[Rect, Rect, bool] | None:
    """A monitor's rectangle, work area and whether it is the primary; None when Windows will not say."""
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not handle or not user32().GetMonitorInfoW(handle, ctypes.byref(info)):
        return None
    return _rect(info.rcMonitor), _rect(info.rcWork), bool(info.dwFlags & MONITORINFOF_PRIMARY)


def monitors() -> list[Monitor]:
    """Every monitor in the OS's order. Call it per-monitor DPI aware for physical pixels."""
    found: list[Monitor] = []

    def visit(handle, _dc, rect, _data) -> bool:
        info = monitor_info(handle)
        found.append(Monitor(handle, _rect(rect.contents), info and info[1], bool(info and info[2])))
        return True

    if not user32().EnumDisplayMonitors(None, None, MONITORENUMPROC(visit), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return found


def virtual_screen() -> Rect:
    """The whole virtual screen (every monitor); its left and top are negative with a monitor left of or above the
    primary."""
    m = user32().GetSystemMetrics
    left, top = m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN)
    return left, top, left + m(SM_CXVIRTUALSCREEN), top + m(SM_CYVIRTUALSCREEN)


def visible_windows() -> list[int]:
    """Every visible top-level window, in z-order."""
    u, found = user32(), []
    u.EnumWindows(WNDENUMPROC(lambda h, _: (u.IsWindowVisible(h) and found.append(h)) or True), 0)
    return found


def window_at(x: int, y: int) -> int:
    """The top-level window a click at the point goes to (0 for none); a click-through one (the border) is passed."""
    return user32().GetAncestor(user32().WindowFromPoint(wintypes.POINT(x, y)), GA_ROOT) or 0


def window_pid(hwnd: int) -> int:
    """The process that owns the window (0 for none)."""
    pid = wintypes.DWORD()
    user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def image_name(pid: int) -> str:
    """A process's program, lower case (`chrome.exe`); empty when it cannot be read."""
    k = kernel32()
    process = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(size)):
            return ""
        return PureWindowsPath(buf.value).name.lower()
    finally:
        k.CloseHandle(process)
