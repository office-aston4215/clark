"""Settling after an action: wait until the screen stops changing instead of a fixed pause. UI Automation
structure-changed and property-changed events on the foreground window's subtree call `Settler.event`; `wait` returns
once no event came for `quiet_ms`, or gives up after `max_ms`. The handlers follow the foreground window (a new
window after `open_app` or a dialog has its own events); if they cannot be registered, each wait sleeps its maximum and
the failure is logged once. COM is MTA (`control._com`), so events arrive without a message pump."""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable

from clark.screen import win32

log = logging.getLogger("clark.screen")

SETTLE_QUIET_MS, SETTLE_MAX_MS = 150, 1000  # after each action
SETTLE_FINAL_QUIET_MS, SETTLE_FINAL_MAX_MS = 300, 2000  # before a batch's observation
POLL_SECONDS = 0.01

Register = Callable[["Settler", int], Callable[[], None]]  # (settler, hwnd) -> remover


def _foreground() -> int:
    return win32.user32().GetForegroundWindow() or 0


class Settler:
    """One per session. `stop()` (any thread, no COM) cuts every wait short and keeps new handlers from being
    registered; `close()` removes the handlers and belongs on the thread that registered them (the screen thread)."""

    def __init__(
        self,
        clock=time.monotonic,
        sleep=None,
        foreground: Callable[[], int] = _foreground,
        register: Register | None = None,
    ):
        self._stopped = threading.Event()
        self._clock, self._foreground = clock, foreground
        self._sleep = sleep or self._stopped.wait  # interruptible: a take-back or the end of the session cuts it
        self._register = register or uia_handlers
        self._lock = threading.Lock()  # guards the registration state below
        self._hwnd: int | None = None
        self._remove: Callable[[], None] | None = None
        self._ok = False
        self._warned = False
        self._last = float("-inf")
        self._since = 0.0  # where the last wait began to count its quiet

    def event(self) -> None:
        """Called from the UIA handlers (any thread): the screen changed just now."""
        self._last = self._clock()

    def stop(self) -> None:
        self._stopped.set()

    def _follow(self, hwnd: int) -> None:
        """Make the handlers watch `hwnd`; the old ones come off first. A failure leaves `_hwnd` unset: retried."""
        with self._lock:
            if self._stopped.is_set() or (hwnd == self._hwnd and self._ok):
                return
            self._unregister()
            try:
                self._remove = self._register(self, hwnd)
            except Exception as e:  # noqa: BLE001 - COMError or anything else: settle by waiting the maximum
                if not self._warned:
                    self._warned = True
                    log.warning(
                        "settle: UI events could not be registered (%s); each wait takes its maximum", type(e).__name__
                    )
                return
            self._hwnd, self._ok = hwnd, True
            if self._stopped.is_set():  # the session ended while registering
                self._unregister()

    def wait(self, quiet_ms: int, max_ms: int, again: bool = False) -> bool:
        """True when `quiet_ms` passed without an event, False when it gave up after `max_ms` (registration counts).
        `again`: nothing was done to the screen since the last wait, so the quiet that one saw counts too, as long as
        the same window was watched all along."""
        start = self._clock()
        hwnd = self._foreground()
        if not (again and hwnd and self._ok and hwnd == self._hwnd):
            self._since = start
        if hwnd:  # no foreground window (a switch): nothing to watch, wait the quiet time only
            self._follow(hwnd)
            if not self._ok:
                self._sleep(max(max_ms / 1000 - (self._clock() - start), 0))
                return False
        while not self._stopped.is_set():
            now = self._clock()
            if (now - max(self._last, self._since)) * 1000 >= quiet_ms:
                return True
            if (now - start) * 1000 >= max_ms:
                return False
            self._sleep(POLL_SECONDS)
        return False

    def _unregister(self) -> None:
        remove, self._remove, self._hwnd, self._ok = self._remove, None, None, False
        if remove:
            try:
                remove()
            except Exception:  # noqa: BLE001 - the window is gone, its handlers with it
                log.debug("settle: removing the handlers failed")

    def close(self) -> None:
        self.stop()
        with self._lock:
            self._unregister()


def disown(variant) -> None:
    """Empty a VARIANT a COM caller passed by value into a comtypes callback. ctypes hands the callback a bitwise copy
    that owns its buffer, and comtypes' `VARIANT.__del__` clears it: the BSTR the caller still owns (a Name or a Value)
    would be freed twice, which corrupts the heap and kills the process (0xC0000374). The emptied copy frees nothing."""
    ctypes.memset(ctypes.addressof(variant), 0, ctypes.sizeof(variant))


def uia_handlers(settler: Settler, hwnd: int) -> Callable[[], None]:
    """Register structure-changed and property-changed (Name, Value, BoundingRectangle) handlers on `hwnd`'s subtree;
    returns the remover. Raises when UI Automation refuses."""
    from comtypes import COMObject

    from clark.screen import uia

    ui, auto = uia._automation()

    class Handler(COMObject):
        _com_interfaces_ = [ui.IUIAutomationStructureChangedEventHandler, ui.IUIAutomationPropertyChangedEventHandler]  # noqa: RUF012 - comtypes reads it as a list

        def HandleStructureChangedEvent(self, sender, change_type, runtime_id):
            settler.event()

        def HandlePropertyChangedEvent(self, sender, property_id, new_value):
            disown(new_value)
            settler.event()

    handler = Handler()
    on_structure = handler.QueryInterface(ui.IUIAutomationStructureChangedEventHandler)
    on_property = handler.QueryInterface(ui.IUIAutomationPropertyChangedEventHandler)
    element = auto.ElementFromHandle(hwnd)
    props = (ctypes.c_int * 3)(ui.UIA_NamePropertyId, ui.UIA_ValueValuePropertyId, ui.UIA_BoundingRectanglePropertyId)
    auto.AddStructureChangedEventHandler(element, ui.TreeScope_Subtree, None, on_structure)
    try:
        auto.AddPropertyChangedEventHandler(element, ui.TreeScope_Subtree, None, on_property, props)
    except Exception:
        auto.RemoveStructureChangedEventHandler(element, on_structure)
        raise

    def remove() -> None:
        try:
            auto.RemoveStructureChangedEventHandler(element, on_structure)
        finally:  # the second handler comes off even if the first remove raised
            auto.RemovePropertyChangedEventHandler(element, on_property)

    return remove
