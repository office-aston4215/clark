"""The input hold: while Clark acts, low-level keyboard and mouse hooks drop the owner's input and pass
injected input (Clark's `SendInput`). The Copilot key arrives as LWin+LShift+F23 and takes the device back. In the
notice before that, the hold only listens: every key passes but the Copilot key, which refuses the start. The hooks do
not see touchpad scrolling, the pen or touch: `shield.py` keeps those from the apps, on the same thread.

`decide` is pure. `Hold` runs both hooks on its own thread with a message loop (the system calls a low-level hook on
the thread that installed it). A hook procedure that takes longer than LowLevelHooksTimeout (at most 1 s) is removed
silently by Windows, so the procedure only decides; the take-back callback runs on a thread of its own. Any error in
the procedure passes the event: the owner is never locked out by a bug. Ctrl+Alt+Del never reaches a hook.
Constants and structures are from the Windows SDK headers (WinUser.h).
"""

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Literal

from clark.screen import shield, win32
from clark.screen.win32 import HOOKPROC, WM_QUIT, WM_USER

log = logging.getLogger("clark.screen")

WH_KEYBOARD_LL, WH_MOUSE_LL, HC_ACTION = 13, 14, 0
LLKHF_INJECTED, LLKHF_UP, LLMHF_INJECTED = 0x10, 0x80, 0x01
LWIN, LSHIFT, VK_F23 = 0x5B, 0xA0, 0x86
LCONTROL, RCONTROL, VK_CONTROL = 0xA2, 0xA3, 0x11
CONTROLS = frozenset({LCONTROL, RCONTROL})
COPILOT = frozenset({LWIN, LSHIFT})  # held when F23 goes down
VK_MASK = 0xE8  # unassigned: a down/up of it before the LWin up keeps Start closed
# mouse message -> (button's virtual key, down); XBUTTON messages name the button in mouseData's high word
BUTTONS = {
    0x0201: (0x01, True),
    0x0202: (0x01, False),
    0x0204: (0x02, True),
    0x0205: (0x02, False),
    0x0207: (0x04, True),
    0x0208: (0x04, False),
    0x020B: (None, True),
    0x020C: (None, False),
}
XBUTTONS = {1: 0x05, 2: 0x06}

Verdict = Literal["pass", "drop", "take_back", "stop"]


@dataclass(frozen=True)
class KeyEvent:
    vk: int
    down: bool
    held: frozenset[int] = frozenset()  # keys and buttons whose physical down was dropped and not yet released


@dataclass(frozen=True)
class MouseEvent:
    button: int | None  # the button's virtual key; None for a move or a wheel turn
    down: bool
    held: frozenset[int] = frozenset()


def decide(event: KeyEvent | MouseEvent, injected: bool) -> Verdict:
    """Injected passes. The Copilot chord takes back; with Ctrl held it is the stop. A release whose press the hold
    never saw passes (it went down before the hold began; dropping it would leave it stuck). Every other physical
    event is dropped."""
    if injected:
        return "pass"
    key = event.vk if isinstance(event, KeyEvent) else event.button
    if isinstance(event, KeyEvent) and event.down and key == VK_F23 and COPILOT <= event.held:
        return "stop" if event.held & CONTROLS else "take_back"
    if key is not None and not event.down and key not in event.held:
        return "pass"
    return "drop"


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def ctrl_down() -> bool:
    """Either Ctrl key is physically down now (GetAsyncKeyState's high bit; VK_CONTROL covers left and right). Not valid
    for a key whose press a hook dropped."""
    return bool(win32.user32().GetAsyncKeyState(VK_CONTROL) & 0x8000)


def _mask() -> None:
    from clark.screen.desktop import KEYUP, _key, _send  # here: UI Automation comes with it

    _send(_key(VK_MASK), _key(VK_MASK, flags=KEYUP))


class Hold:
    """`start(on_take_back, on_stop=None)` installs both hooks and returns once they are in place (raises if either
    fails); `stop()` removes them, from any thread, any number of times. `on_take_back` is called once per hold, on its
    own thread; the hold stays on until `stop()`. Ctrl+Copilot runs `on_stop` (when given) and then `on_take_back` on
    that thread. The hold's hook is installed after the always-on stop hook (`device/stopkey.py`), so it is called
    first and drops the chord: the hold itself must see it.

    With `block=False` (the notice) the owner's input passes until `block()`; the Copilot key takes back all the same.
    Then the system saw its LWin go down but not its F23, so VK_MASK is sent to keep Start closed."""

    def __init__(self, on_owner_input: Callable[[], None] | None = None):
        self._on_owner_input = on_owner_input  # the owner's blocked input never reaches the hooks after this one
        self._on_take_back: Callable[[], None] | None = None
        self._on_stop: Callable[[], object] | None = None
        self._ctrl = ctrl_down  # replaceable in tests
        self._held: set[int] = set()
        self._before: set[int] = set()  # keys and buttons already down when the hold began
        self._taken = False
        self._blocking = True  # False during the notice
        self._mask = _mask  # replaceable in tests
        self._released = threading.Event()  # the Copilot key that took back is up again
        self._hooks: list[int] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._shield = shield.Shield(self._touched)

    def _touched(self) -> bool:
        """The owner touches the touchpad, the pen or the screen: whether that is kept from the apps now."""
        if self._on_owner_input:
            self._on_owner_input()
        return self._blocking and not self._taken

    def _feed(self, key: int | None, down: bool, injected: bool, mouse: bool = False) -> Verdict:
        if not injected and self._on_owner_input:
            self._on_owner_input()
        if self._taken:  # taken back: the owner's input is free at once, whether or not stop() comes
            if injected or key not in self._held or down and key != VK_F23:
                return "pass"
            if not down:  # the release of a dropped press (the chord's keys): it must not land alone
                self._held.discard(key)
                if key == VK_F23:
                    self._released.set()
            return "drop"  # F23's repeats too: the stop key's hook would take one for a press that asks for a talk
        if not self._blocking:
            return self._listen(key, down, injected)
        held = frozenset(self._held)
        ctrl_before = not held & CONTROLS and self._before & CONTROLS
        # A Ctrl held from before the hold is not in `held` (its release removes it from `_before`). Confirm it is still
        # down: a missed key-up must not make a plain Copilot press a stop.
        if key == VK_F23 and down and COPILOT <= held and ctrl_before and self._ctrl():
            held |= {LCONTROL}
        verdict = decide(MouseEvent(key, down, held) if mouse else KeyEvent(key or 0, down, held), injected)
        if not injected and key is not None:
            if down and key not in self._before:  # a key held from before repeats its down: its up must pass
                self._held.add(key)
            elif not down:
                self._held.discard(key)
                self._before.discard(key)
        if verdict in ("take_back", "stop") and self._on_take_back:
            self._take(verdict == "stop")
        return verdict

    def _listen(self, key: int | None, down: bool, injected: bool) -> Verdict:
        """The notice: only the Copilot key's F23 is taken. What is down now is down for the system too (`_before`)."""
        if injected or key is None:
            return "pass"
        if key == VK_F23 and down and COPILOT <= self._before:
            self._held.add(key)
            verdict = "stop" if self._ctrl() else "take_back"
            self._take(verdict == "stop", mask=True)
            return verdict
        self._before.add(key) if down else self._before.discard(key)
        return "pass"

    def _take(self, stop: bool, mask: bool = False) -> None:
        self._taken = True
        self._shield.lower()  # on the hold's own thread (its hook)
        threading.Thread(target=self._finish, args=(stop, mask), name="clark-take-back", daemon=True).start()

    def _finish(self, stop: bool, mask: bool = False) -> None:
        """The stop first; a failing stop callback never keeps the device from being taken back."""
        if mask:
            try:
                self._mask()
            except OSError:  # UIPI: the foreground window runs elevated
                log.exception("hold: the Copilot key's Win press was not masked; Start may open")
        try:
            if stop and self._on_stop:
                self._on_stop()
        except Exception:
            log.exception("hold: the stop callback failed")
        finally:
            if self._on_take_back:
                self._on_take_back()

    def start(
        self, on_take_back: Callable[[], None], on_stop: Callable[[], object] | None = None, block: bool = True
    ) -> None:
        if self._thread:
            return
        self._on_take_back, self._on_stop, self._held, self._taken = on_take_back, on_stop, set(), False
        self._blocking = block
        self._released.clear()
        state = win32.user32().GetAsyncKeyState
        self._before = {vk for vk in range(1, 256) if state(vk) & 0x8000}
        ready, failed = threading.Event(), []
        self._thread = threading.Thread(target=self._run, args=(ready, failed), name="clark-hold", daemon=True)
        self._thread.start()
        ready.wait()
        if failed:
            self.stop()
            raise failed[0]

    def block(self) -> None:
        """The notice is over: the owner's input is dropped from here on, but for the releases of what is down."""
        self._blocking = True

    def wait_released(self, seconds: float) -> None:
        """Until the Copilot key that took back is up again (its repeats must still be dropped), `seconds` at most."""
        self._released.wait(seconds)

    def stop(self) -> None:
        user32 = win32.user32()
        self._unhook(user32)
        thread, self._thread = self._thread, None
        if thread:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            thread.join(5)

    def _unhook(self, user32) -> None:
        with self._lock:
            hooks, self._hooks = self._hooks, []
        for h in hooks:
            if not user32.UnhookWindowsHookEx(h):
                log.error("hold: UnhookWindowsHookEx failed (%s)", ctypes.get_last_error())

    def _run(self, ready: threading.Event, failed: list) -> None:
        """`ready` is set on every path (a finally), so `start()` never waits forever; any failure before the loop
        goes into `failed` for `start()` to raise."""
        try:
            user32 = win32.user32()
            msg = wintypes.MSG()
            self._install(user32, msg)
        except Exception as e:  # noqa: BLE001 - every failure reaches start(), which raises it
            failed.append(e)
            return
        finally:
            ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:  # the hooks are called while it waits
                user32.DispatchMessageW(ctypes.byref(msg))  # the shield's
        finally:
            self._unhook(user32)
            self._shield.close()

    def _install(self, user32, msg) -> None:
        kernel32 = win32.kernel32()
        self._tid = kernel32.GetCurrentThreadId()
        user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, 0)  # makes the queue stop() posts WM_QUIT to

        def on_key(code, wparam, lparam):
            try:
                if code == HC_ACTION:
                    k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if self._feed(k.vkCode, not k.flags & LLKHF_UP, bool(k.flags & LLKHF_INJECTED)) != "pass":
                        return 1
            except Exception:
                log.exception("hold: keyboard hook")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def on_mouse(code, wparam, lparam):
            try:
                if code == HC_ACTION:
                    m = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    button, down = BUTTONS.get(wparam, (None, False))
                    if wparam in (0x020B, 0x020C):
                        button = XBUTTONS.get(m.mouseData >> 16)
                    if self._feed(button, down, bool(m.flags & LLMHF_INJECTED), mouse=True) != "pass":
                        return 1
            except Exception:
                log.exception("hold: mouse hook")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._procs = (HOOKPROC(on_key), HOOKPROC(on_mouse))  # referenced while hooked
        module = kernel32.GetModuleHandleW(None)
        for kind, proc in zip((WH_KEYBOARD_LL, WH_MOUSE_LL), self._procs, strict=True):
            h = user32.SetWindowsHookExW(kind, proc, module, 0)
            if not h:
                raise ctypes.WinError(ctypes.get_last_error())
            with self._lock:
                self._hooks.append(h)
        try:
            self._shield.open()
        except Exception:  # keys, clicks and the wheel are still held
            log.exception("hold: no shield; touchpad scrolling, the pen and touch are not blocked")
