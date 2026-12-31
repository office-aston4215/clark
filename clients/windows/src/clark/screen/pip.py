"""Picture-in-picture stash: a browser's PIP window is moved off screen before the first observation and
put back at its exact rectangle at the end; one that cannot be moved is closed instead (D-CR). Window calls run in
physical pixels (per-monitor DPI aware), so a rectangle read is the rectangle written back."""

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass

from clark.screen import uia, win32
from clark.screen.capture import physical_pixels
from clark.screen.win32 import Rect

log = logging.getLogger("clark.screen")

SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010


@dataclass(frozen=True)
class Stashed:
    hwnd: int
    rect: Rect


def _rect(hwnd: int) -> Rect | None:
    r = wintypes.RECT()
    return (r.left, r.top, r.right, r.bottom) if win32.user32().GetWindowRect(hwnd, ctypes.byref(r)) else None


def _move(hwnd: int, rect: Rect) -> bool:
    left, top, right, bottom = rect
    ok = win32.user32().SetWindowPos(hwnd, None, left, top, right - left, bottom - top, SWP_NOZORDER | SWP_NOACTIVATE)
    if not ok:
        log.error("pip: SetWindowPos failed for %#x (%s)", hwnd, ctypes.get_last_error())
    return bool(ok)


def _close(hwnd: int) -> None:
    if not uia.is_pip(hwnd):  # the handle may have been reused since it was listed
        return
    if not win32.user32().PostMessageW(hwnd, win32.WM_CLOSE, 0, 0):
        log.error("pip: closing %#x failed (%s)", hwnd, ctypes.get_last_error())


def _far() -> tuple[int, int]:
    """A point just right of the whole virtual desktop (every monitor)."""
    _, top, right, _ = win32.virtual_screen()
    return right + 100, top


def stash() -> list[Stashed]:
    """Move every browser PIP window off screen; what to give `restore`."""
    stashed = []
    with physical_pixels():
        x, y = _far()
        for hwnd in win32.visible_windows():
            rect = _rect(hwnd) if uia.is_pip(hwnd) else None
            if not rect:
                continue
            if _move(hwnd, (x, y, x + rect[2] - rect[0], y + rect[3] - rect[1])):
                stashed.append(Stashed(hwnd, rect))
            else:  # one that stays on screen would cover the task: closed, and not brought back (D-CR)
                _close(hwnd)
    return stashed


def restore(stashed: list[Stashed]) -> None:
    """Put each window back at its rectangle; one closed meanwhile is skipped (logged)."""
    with physical_pixels():
        for s in stashed:
            _move(s.hwnd, s.rect)
