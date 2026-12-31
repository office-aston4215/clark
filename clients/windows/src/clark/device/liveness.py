"""What this computer reports besides screen, lock and earphones: the foreground app, the owner's last input and the
battery (liveness fields, not trigger fields).

Only the owner's input counts as input. Low-level keyboard and mouse hooks (on a thread of their own, like
`stopkey.py`) record it in a `notice.OwnerInput` and skip events flagged injected (Clark's computer-use
`SendInput` is injected). The hooks do not see touchpad scrolling, the pen or touch, so the same thread also takes the
raw input reports of those (`screen/shield.py`); Clark never makes such input. Without the hooks, `OwnerInput.last()`
falls back to `GetLastInputInfo`. The hooks never drop an event: they always call `CallNextHookEx`.
"""

import asyncio
import ctypes
import logging
import os
import threading
from collections.abc import Callable
from ctypes import wintypes
from datetime import datetime, timedelta

from clark.protocol.liveness import INPUT_REPORT_SECONDS
from clark.screen import notice, shield, win32
from clark.screen.hold import (
    HC_ACTION,
    KBDLLHOOKSTRUCT,
    LLKHF_INJECTED,
    LLMHF_INJECTED,
    MSLLHOOKSTRUCT,
    WH_KEYBOARD_LL,
    WH_MOUSE_LL,
)
from clark.screen.win32 import HOOKPROC, WM_INPUT, WM_QUIT, WM_USER

log = logging.getLogger("clark.device")

LIVENESS_POLL_SECONDS = 5  # ruling 9
HWND_MESSAGE = -3  # the parent of a window that only gets messages
BATTERY_UNKNOWN = 255  # SYSTEM_POWER_STATUS.BatteryLifePercent


def keyboard_injected(flags: int) -> bool:
    return bool(flags & LLKHF_INJECTED)


def mouse_injected(flags: int) -> bool:
    return bool(flags & LLMHF_INJECTED)  # also set with LLMHF_LOWER_IL_INJECTED


class InputHooks:
    """`start()` installs both hooks and returns once they are in place (raises if one fails); `stop()` removes them,
    from any thread, any number of times. Without the touch reports (logged) the hooks still work."""

    def __init__(self, owner: notice.OwnerInput):
        self.owner = owner
        self._hooks: list = []
        self._thread: threading.Thread | None = None
        self._tid = 0

    def start(self) -> None:
        if self._thread:
            return
        ready, failed = threading.Event(), []
        self._thread = threading.Thread(target=self._run, args=(ready, failed), name="clark-input-hooks", daemon=True)
        self._thread.start()
        ready.wait()
        if failed:
            self.stop()
            raise failed[0]
        self.owner.hooks_started()

    def stop(self) -> None:
        self.owner.hooks_stopped()
        user32 = win32.user32()
        hooks, self._hooks = self._hooks, []
        for hook in hooks:
            if not user32.UnhookWindowsHookEx(hook):
                log.error("input hooks: UnhookWindowsHookEx failed (%s)", ctypes.get_last_error())
        thread, self._thread = self._thread, None
        if thread:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            thread.join(5)

    def _run(self, ready: threading.Event, failed: list) -> None:
        user32, msg = win32.user32(), wintypes.MSG()
        try:
            self._install(user32, msg)
        except Exception as e:  # noqa: BLE001 - every failure reaches start(), which raises it
            failed.append(e)
            ready.set()
            return
        touch = self._listen(user32)
        ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:  # the hooks are called while it waits
            if msg.message == WM_INPUT:
                self.owner.seen()
            user32.DispatchMessageW(ctypes.byref(msg))  # DefWindowProc frees the report
        if touch:
            shield.listen(None)
            user32.DestroyWindow(touch)

    def _listen(self, user32) -> int | None:
        """The window the touch reports are posted to, on this thread."""
        hwnd = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
        if not hwnd or not shield.listen(hwnd):
            log.error(
                "input hooks: touchpad scrolling, the pen and touch do not count as use (%s)", ctypes.get_last_error()
            )
        return hwnd

    def _install(self, user32, msg) -> None:
        kernel32 = win32.kernel32()
        self._tid = kernel32.GetCurrentThreadId()
        user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, 0)  # makes the queue stop() posts WM_QUIT to

        def procedure(struct, injected: Callable[[int], bool]):
            def hook(code, wparam, lparam):
                try:
                    if code == HC_ACTION and not injected(ctypes.cast(lparam, ctypes.POINTER(struct)).contents.flags):
                        self.owner.seen()
                except Exception:
                    log.exception("input hooks")
                return user32.CallNextHookEx(None, code, wparam, lparam)

            return HOOKPROC(hook)

        self._procs = (procedure(KBDLLHOOKSTRUCT, keyboard_injected), procedure(MSLLHOOKSTRUCT, mouse_injected))
        module = kernel32.GetModuleHandleW(None)
        for kind, proc in zip((WH_KEYBOARD_LL, WH_MOUSE_LL), self._procs, strict=True):
            hook = user32.SetWindowsHookExW(kind, proc, module, 0)
            if not hook:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hooks.append(hook)


def foreground_app() -> str | None:
    """The foreground window's program image name, lower case (`chrome.exe`); None when there is none or it cannot
    be read."""
    hwnd = win32.user32().GetForegroundWindow()
    if not hwnd:
        return None
    pid = win32.window_pid(hwnd)
    if pid == os.getpid():  # Clark's own toast or overlay is not the owner's app
        return None
    return win32.image_name(pid) or None


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def _power_percent() -> int:
    status = SYSTEM_POWER_STATUS()
    if not win32.kernel32().GetSystemPowerStatus(ctypes.byref(status)):
        return BATTERY_UNKNOWN
    return status.BatteryLifePercent


def battery() -> int | None:
    """The battery charge in percent; None when unknown (255, or no battery)."""
    percent = _power_percent()
    return None if percent == BATTERY_UNKNOWN else percent


async def watch(update: Callable[[dict], None], owner: notice.OwnerInput, sleep=asyncio.sleep) -> None:
    """Every `LIVENESS_POLL_SECONDS`: the foreground app and battery (the caller's `update` drops repeats), and the
    last input when it moved `INPUT_REPORT_SECONDS` or more since the one reported. `network` stays unset."""
    reported: datetime | None = None
    while True:
        try:
            fields = {
                "foreground_app": await asyncio.to_thread(foreground_app),
                "battery": await asyncio.to_thread(battery),
            }
            last = await asyncio.to_thread(owner.last)
        except Exception:  # a cosmetic field never ends the gather: the device link and voice live on
            log.exception("liveness: a read failed; this poll is skipped")
            await sleep(LIVENESS_POLL_SECONDS)
            continue
        if last and (reported is None or last - reported >= timedelta(seconds=INPUT_REPORT_SECONDS)):
            reported = fields["last_input_at"] = last
        update(fields)
        await sleep(LIVENESS_POLL_SECONDS)
