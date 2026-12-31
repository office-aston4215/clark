"""The screenshot: one monitor (default the one holding the foreground window) or the whole virtual
screen through GDI, scaled down by GDI to at most `max_width` pixels wide, encoded as JPEG by Pillow at Android's
quality (90). Constants are from the Windows SDK headers (wingdi.h, WinUser.h, windef.h)."""

import ctypes
import io
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from typing import Literal

from PIL import Image

from clark.screen import win32
from clark.screen.win32 import Rect

SRCCOPY, CAPTUREBLT, HALFTONE, BI_RGB, DIB_RGB_COLORS = 0x00CC0020, 0x40000000, 4, 0, 0
MONITOR_DEFAULTTONEAREST = 2
PER_MONITOR_AWARE_V2 = -4  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2


@contextmanager
def physical_pixels() -> Iterator[None]:
    """Run the block with this thread per-monitor DPI aware: sizes and rectangles in physical pixels, as UI
    Automation gives them. The thread's earlier awareness comes back after."""
    user32 = win32.user32()
    old = user32.SetThreadDpiAwarenessContext(PER_MONITOR_AWARE_V2)
    try:
        yield
    finally:
        if old:
            user32.SetThreadDpiAwarenessContext(old)


def physical_pixels_process() -> None:
    """Make the whole process per-monitor DPI aware (v2) once at its start, before any window, capture or UI
    Automation work: every thread, including ones made later, then works in physical pixels."""
    if not win32.user32().SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2):  # already set (manifest or earlier call)
        logging.getLogger("clark.screen").error("SetProcessDpiAwarenessContext failed (%s)", ctypes.get_last_error())


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class UnknownMonitor(ValueError):
    """A monitor index that does not exist; the text names the valid range."""


@dataclass(frozen=True)
class Capture:
    """Where a screenshot came from: screen pixel = screenshot pixel / scale + (left, top)."""

    scale: float
    left: int
    top: int


def _monitor_rects() -> list[tuple[Rect, bool]]:
    """Every monitor's rectangle and whether it is the primary, in the OS's order."""
    return [(m.rect, m.primary) for m in win32.monitors()]


def _ordered() -> list[Rect]:
    return [r for r, _ in sorted(_monitor_rects(), key=lambda m: (not m[1], m[0][0], m[0][1]))]


def monitors() -> list[Rect]:
    """Monitor rectangles: index 0 is the primary, the others follow by (left, top)."""
    with physical_pixels():
        return _ordered()


def index_of(rect: Rect) -> int:
    """The index in `monitors()` of the monitor with this rectangle (0, the primary, when none matches)."""
    return next((i for i, r in enumerate(monitors()) if r == rect), 0)


def _window_monitor_rect(hwnd: int) -> Rect | None:
    info = win32.monitor_info(win32.user32().MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST))
    return info[0] if info else None


def monitor_of(hwnd: int) -> int:
    """The index of the monitor a window is on (the nearest one when it is on none)."""
    with physical_pixels():
        rect = _window_monitor_rect(hwnd)
    return index_of(rect) if rect else 0


def _foreground_rect() -> Rect | None:
    hwnd = win32.user32().GetForegroundWindow()
    return _window_monitor_rect(hwnd) if hwnd else None


def _grab(left: int, top: int, w: int, h: int, tw: int, th: int) -> bytes:
    """The (w x h) pixels at (left, top) of the virtual screen stretched to tw x th: top-down rows of B, G, R, X
    bytes."""
    user32 = win32.user32()
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ
    gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBrushOrgEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    gdi32.StretchBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.StretchBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
    ]
    gdi32.DeleteObject.argtypes, gdi32.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]

    screen = user32.GetDC(None)
    if not screen:
        raise ctypes.WinError(ctypes.get_last_error())
    mem = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, tw, th)
    try:
        if not mem or not bmp:
            raise OSError("screenshot: no memory bitmap")
        old = gdi32.SelectObject(mem, bmp)
        gdi32.SetStretchBltMode(mem, HALFTONE)
        gdi32.SetBrushOrgEx(mem, 0, 0, None)  # after HALFTONE, as SetStretchBltMode's page says
        ok = gdi32.StretchBlt(mem, 0, 0, tw, th, screen, left, top, w, h, SRCCOPY | CAPTUREBLT)
        gdi32.SelectObject(mem, old)  # GetDIBits needs the bitmap out of every DC
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        info = BITMAPINFOHEADER(
            biSize=ctypes.sizeof(BITMAPINFOHEADER),
            biWidth=tw,
            biHeight=-th,
            biPlanes=1,
            biBitCount=32,
            biCompression=BI_RGB,
        )
        buf = ctypes.create_string_buffer(tw * th * 4)
        if gdi32.GetDIBits(screen, bmp, 0, th, buf, ctypes.byref(info), DIB_RGB_COLORS) != th:
            raise OSError("screenshot: GetDIBits failed")
        return buf.raw
    finally:
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem:
            gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)


JPEG_QUALITY = 90  # Android's (ControlService.kt JPEG_QUALITY): one picture quality on both platforms


def _encode(bgrx: bytes, w: int, h: int) -> bytes:
    """The GDI grab (rows of B, G, R, X) as a JPEG, encoded by Pillow's C code."""
    out = io.BytesIO()
    Image.frombuffer("RGB", (w, h), bgrx, "raw", "BGRX").save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def screenshot(monitor: int | Literal["all"] | None = None, max_width: int = 1280) -> tuple[bytes, Capture]:
    """A monitor (default: the one holding the foreground window, else the primary) or `"all"` (the virtual screen)
    as JPEG, and where it came from: screen pixel = screenshot pixel / scale + (left, top). Only the width cap
    shrinks it, aspect kept. An index with no monitor raises `UnknownMonitor`."""
    with physical_pixels():
        if monitor == "all":
            rect = win32.virtual_screen()
        else:
            rects = _ordered()
            if monitor is None:
                rect = _foreground_rect() or rects[0]
            elif 0 <= monitor < len(rects):
                rect = rects[monitor]
            else:
                raise UnknownMonitor(f"There is no monitor {monitor}; the monitors are 0 to {len(rects) - 1}.")
        left, top, w, h = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
        tw = min(w, max_width)
        th = max(1, round(h * tw / w))
        return _encode(_grab(left, top, w, h, tw, th), tw, th), Capture(tw / w, left, top)
