"""The always-on emergency stop key, Ctrl + the Copilot key (D-CY), and the Copilot key held, which opens a voice
conversation (D-DZ, `talk_key.py`).

The Copilot key sends LWin+LShift+F23 (Microsoft's documented form); with Ctrl held it is the stop. A low-level
keyboard hook on its own thread (the system calls it on the thread that installed it, which needs a message loop)
sees every physical key. It drops one chord: the Copilot key without Ctrl, outside a control hold (F23's down, its
auto-repeats and its up), and the LWin up after it, replaced by VK_MASK down/up and an injected LWin up so Start does
not open. That is what makes the key Clark's: passed through, the chord opens Windows Copilot. Every other event,
Ctrl + Copilot included, goes on through `CallNextHookEx` as before, so it reaches everything else. While a control
hold is on, the hold's own hook (installed later, so called first) drops the chord before this one sees it; the hold
carries its own stop (`hold.py`). Injected input (Clark's own `SendInput`, the mask's included) is never a press. Any
error in the procedure passes the event.

The procedure only records and decides (one slower than the system's hook timeout is removed silently): the stop runs
on a thread of its own; `on_press`, `on_hold`, `on_tap` and the mask run in order on one worker thread; a ticker
thread times the hold while a press is down. `pressed` and `TalkKeyRules` are pure. `on_event(vk, down, flags,
decision)` (key-check only) sees every physical key event, on the hook thread.
"""

import ctypes
import logging
import queue
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

from clark.device.talk_key import KeyDecision, TalkKeyRules
from clark.screen import win32
from clark.screen.desktop import KEYUP, _key, _send
from clark.screen.hold import (
    COPILOT,
    HC_ACTION,
    KBDLLHOOKSTRUCT,
    LLKHF_INJECTED,
    LLKHF_UP,
    LSHIFT,
    LWIN,
    VK_F23,
    VK_MASK,
    WH_KEYBOARD_LL,
    ctrl_down,
)
from clark.screen.win32 import HOOKPROC, WM_QUIT, WM_USER

log = logging.getLogger("clark.device")

TICK_SECONDS = 0.02  # a hold is seen at most this late
KEYEVENTF_EXTENDEDKEY = 0x1  # WinUser.h; LWin is an extended key (the Prototype's mask sets it too)


def pressed(vk: int, down: bool, held: frozenset[int] | set[int], ctrl: bool) -> bool:
    """F23 goes down while Win and Shift are held and Ctrl is down: Ctrl + Copilot."""
    return down and vk == VK_F23 and COPILOT <= held and ctrl


def _now_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class StopKey:
    """`start(on_stop)` installs the hook and returns once it is in place (raises if it fails); `stop()` removes it,
    from any thread, any number of times. `on_stop` runs on a thread of its own; `on_press` (a press went down),
    `on_hold` (still down at COPILOT_HOLD_MS) and `on_tap` (released before) run in order on the worker thread, never
    in the hook procedure."""

    def __init__(
        self,
        on_event: Callable[[int, bool, int, KeyDecision], None] | None = None,
        on_press: Callable[[], object] | None = None,
        on_hold: Callable[[], object] | None = None,
        on_tap: Callable[[], object] | None = None,
    ):
        self.on_event = on_event
        self._on_press, self._on_hold, self._on_tap = on_press, on_hold, on_tap
        self._on_stop: Callable[[], object] = lambda: None
        self._held: set[int] = set()
        self._ctrl = ctrl_down  # replaceable in tests
        self._now = _now_ms  # replaceable in tests
        self._rules = TalkKeyRules()
        self._lock = threading.Lock()  # the rules and `_ticking`, between the hook and the ticker
        self._ticking = False
        self._calls: queue.SimpleQueue[Callable[[], object] | None] = queue.SimpleQueue()
        self._worker: threading.Thread | None = None
        self._hook = None
        self._thread: threading.Thread | None = None
        self._tid = 0

    def feed(self, vk: int, down: bool, injected: bool) -> tuple[bool, KeyDecision]:
        """One key event: whether it is the stop, and what the hook does with it. Injected input (Clark's own
        `SendInput`) is not the owner's: it passes and is neither."""
        if injected or vk not in COPILOT | {VK_F23}:
            return False, KeyDecision.PASS
        if vk in COPILOT:  # Ctrl is read live when F23 arrives: a missed key-up cannot leave it stale
            self._held.add(vk) if down else self._held.discard(vk)
        stop = vk == VK_F23 and down and COPILOT <= self._held and pressed(vk, down, self._held, self._ctrl())
        with self._lock:
            was = self._rules.waiting
            # Ctrl matters to the rules only where it makes the stop, so the stop is their Ctrl: read once, live
            decision = self._rules.on_key(vk, not down, LWIN in self._held, LSHIFT in self._held, stop, self._now())
            press = not was and self._rules.waiting
            tick = press and not self._ticking and self._thread is not None
            self._ticking |= tick
        if press:
            self._post(self._on_press)
        if tick:
            threading.Thread(target=self._tick_while_waiting, name="clark-talk-key", daemon=True).start()
        if decision is KeyDecision.TAP:
            self._post(self._on_tap)
        elif decision is KeyDecision.MASK:
            self._post(self._mask)
        return stop, decision

    def handle(self, vk: int, flags: int) -> bool:
        """The procedure's work for one event; whether it drops it (else `CallNextHookEx`)."""
        down, injected = not flags & LLKHF_UP, bool(flags & LLKHF_INJECTED)
        stop, decision = self.feed(vk, down, injected)
        if self.on_event and not injected:
            self.on_event(vk, down, flags, decision)
        if stop:
            threading.Thread(target=self._call_stop, name="clark-stop", daemon=True).start()
        return decision is not KeyDecision.PASS

    def tick(self) -> bool:
        """One tick of a press: `on_hold` once it is held. Whether it is still waiting."""
        with self._lock:
            held = self._rules.on_tick(self._now()) is KeyDecision.HOLD
            waiting = self._rules.waiting
            if not waiting:
                self._ticking = False  # with the decision, so a press after it starts a new ticker
        if held:
            self._post(self._on_hold)
        return waiting

    def _tick_while_waiting(self) -> None:
        waiting = True
        while waiting:
            time.sleep(TICK_SECONDS)
            waiting = self.tick()

    def _post(self, call: Callable[[], object] | None) -> None:
        if call:
            self._calls.put(call)

    def _work(self) -> None:
        while (call := self._calls.get()) is not None:
            try:
                call()
            except Exception:
                log.exception("Copilot key: a callback failed")

    def _mask(self) -> None:
        """VK_MASK down/up, then the LWin up the hook dropped: Win goes up after another key, so Start stays closed."""
        try:
            _send(_key(VK_MASK), _key(VK_MASK, flags=KEYUP), _key(LWIN, flags=KEYUP | KEYEVENTF_EXTENDEDKEY))
        except OSError:  # UIPI: the foreground window runs elevated; the real LWin up was already dropped
            log.exception("Copilot key: the LWin up was not sent; the Win key may be stuck: press Win once")

    def start(self, on_stop: Callable[[], object]) -> None:
        if self._thread:
            return
        self._on_stop = on_stop
        self._worker = threading.Thread(target=self._work, name="clark-key-calls", daemon=True)
        self._worker.start()
        ready, failed = threading.Event(), []
        self._thread = threading.Thread(target=self._run, args=(ready, failed), name="clark-stop-key", daemon=True)
        self._thread.start()
        ready.wait()
        if failed:
            self.stop()
            raise failed[0]

    def stop(self) -> None:
        user32 = win32.user32()
        hook, self._hook = self._hook, None
        if hook and not user32.UnhookWindowsHookEx(hook):
            log.error("stop key: UnhookWindowsHookEx failed (%s)", ctypes.get_last_error())
        thread, self._thread = self._thread, None
        if thread:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            thread.join(5)
        worker, self._worker = self._worker, None
        if worker:
            self._calls.put(None)
            worker.join(5)

    def _run(self, ready: threading.Event, failed: list) -> None:
        """`ready` is set on every path, so `start()` never waits forever; a failure before the loop is raised there."""
        user32 = win32.user32()
        msg = wintypes.MSG()
        try:
            self._install(user32, msg)
        except Exception as e:  # noqa: BLE001 - every failure reaches start(), which raises it
            failed.append(e)
            return
        finally:
            ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass  # the hook is called while this thread waits for messages

    def _install(self, user32, msg) -> None:
        kernel32 = win32.kernel32()
        self._tid = kernel32.GetCurrentThreadId()
        user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, 0)  # makes the queue stop() posts WM_QUIT to

        def on_key(code, wparam, lparam):
            try:
                if code == HC_ACTION:
                    k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if self.handle(k.vkCode, k.flags):
                        return 1
            except Exception:
                log.exception("stop key: keyboard hook")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._proc = HOOKPROC(on_key)  # referenced while hooked
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        if not hook:
            raise ctypes.WinError(ctypes.get_last_error())
        self._hook = hook

    def _call_stop(self) -> None:
        try:
            self._on_stop()
        except Exception:
            log.exception("stop key: the stop callback failed")
