"""The real Windows desktop for `act.run_batch`: UI Automation patterns first, `SendInput` as the fallback, window
actions through user32."""
# `perform`'s `cx` and `cy` are set for every op of NODE_OPS, and only those use them.
# pyright: reportPossiblyUnboundVariable=false

from __future__ import annotations

import ctypes
import os
import time
from collections.abc import Callable
from ctypes import wintypes

from clark.common.credentials import site_allowed
from clark.protocol.contracts import Action, Node, Observation
from clark.protocol.device import LONG_PRESS_MS
from clark.screen import shield, uia, win32
from clark.screen.act import (
    NODE_OPS,
    WINDOW_OPS,
    FieldRefused,
    WindowRefused,
    _unsendable,
    app_name_ok,
    field_ok,
    link_ok,
    root_of,
)
from clark.screen.settle import (
    SETTLE_FINAL_MAX_MS,
    SETTLE_FINAL_QUIET_MS,
    SETTLE_MAX_MS,
    SETTLE_QUIET_MS,
    Settler,
)

ULONG_PTR = ctypes.c_size_t
KEYUP, UNICODE = 0x2, 0x4  # KEYEVENTF_*
MOVE, LDOWN, LUP, RDOWN, RUP, WHEEL, HWHEEL, VIRTUALDESK, ABSOLUTE = 1, 2, 4, 8, 0x10, 0x800, 0x1000, 0x4000, 0x8000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _Union(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]  # the real union also has HARDWAREINPUT; MOUSEINPUT is larger


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]  # type 0 mouse, 1 keyboard


VK = {
    "ctrl": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "space": 0x20,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    **{f"f{k}": 0x6F + k for k in range(1, 13)},
}
PATTERN_IDS = {"invoke": 10000, "value": 10002, "scroll": 10004, "expand": 10005, "select": 10010, "toggle": 10015}
# ScrollAmount: LargeDecrement 0, NoAmount 2, LargeIncrement 3
SCROLL = {"up": (2, 0), "down": (2, 3), "left": (0, 2), "right": (3, 2)}  # (horizontal, vertical)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER = 0x1, 0x2, 0x4
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
CLARK_APP = "clark"  # the Clark app's program (build.gradle.kts packageName), another process than this one
TOAST_HOSTS = frozenset({"shellexperiencehost", "shellhost"})  # Windows' toasts and its notification centre


def window_op(u, hwnd: int, a: Action) -> None:
    """One window action on `hwnd`. Every BOOL is checked and the result judged by the window's own state, because
    these calls fail quietly (the foreground lock, a higher-integrity window). `close` only asks the window to close:
    it may stay open (an unsaved-changes prompt)."""
    op = a.op
    if op == "focus":
        ok = bool(u.SetForegroundWindow(hwnd)) and u.GetForegroundWindow() == hwnd
    elif op == "minimize":
        u.ShowWindow(hwnd, SW_MINIMIZE)
        ok = bool(u.IsIconic(hwnd))
    elif op == "maximize":
        u.ShowWindow(hwnd, SW_MAXIMIZE)
        ok = bool(u.IsZoomed(hwnd))
    elif op == "restore":
        u.ShowWindow(hwnd, SW_RESTORE)
        ok = not u.IsIconic(hwnd) and not u.IsZoomed(hwnd)
    elif op == "close":
        ok = bool(u.PostMessageW(hwnd, win32.WM_CLOSE, 0, 0))
    elif op == "move":
        x, y = _point(a.x, a.y)
        ok = bool(u.SetWindowPos(hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER))
    else:  # resize
        if a.width is None or a.height is None:
            raise WindowRefused("resize needs width and height")
        ok = bool(u.SetWindowPos(hwnd, None, 0, 0, a.width, a.height, SWP_NOMOVE | SWP_NOZORDER))
    if not ok:
        raise WindowRefused(f"{op} was refused by Windows")


def _send(*events: INPUT) -> None:
    if mouse := [e.mi.dwFlags for e in events if e.type == 0]:
        shield.let_through(held=any(f & (LDOWN | RDOWN) for f in mouse) and not any(f & (LUP | RUP) for f in mouse))
    arr = (INPUT * len(events))(*events)
    if win32.user32().SendInput(len(events), arr, ctypes.sizeof(INPUT)) != len(events):
        raise OSError("SendInput was blocked")  # UIPI: the foreground window runs elevated


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(type=1, ki=KEYBDINPUT(vk, scan, flags, 0, 0))


def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> INPUT:
    return INPUT(type=0, mi=MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0))


def _point(x: int | None, y: int | None) -> tuple[int, int]:
    if x is None or y is None:
        raise ValueError("the action needs both coordinates")
    return x, y


def _abs(x: int, y: int) -> tuple[int, int]:
    """Screen pixels to 0..65535 over the whole virtual desktop (all monitors)."""
    left, top, right, bottom = win32.virtual_screen()
    return round((x - left) * 65535 / max(right - left - 1, 1)), round((y - top) * 65535 / max(bottom - top - 1, 1))


def _move_to(x: int, y: int) -> INPUT:
    return _mouse(MOVE | ABSOLUTE | VIRTUALDESK, *_abs(x, y))


def _click_at(x: int, y: int, down: int = LDOWN, up: int = LUP, times: int = 1) -> None:
    _send(_move_to(x, y))
    for _ in range(times):
        _send(_mouse(down), _mouse(up))


def _type(text: str, guard=None) -> None:
    for ch in text:
        if guard:
            guard()  # raises when the focus moved: the rest of a secret must not go elsewhere
        if ch in "\r\n":
            _send(_key(VK["enter"]), _key(VK["enter"], flags=KEYUP))
            continue
        for unit in range(len(ch.encode("utf-16-le")) // 2):  # one event pair per UTF-16 unit (surrogates)
            code = int.from_bytes(ch.encode("utf-16-le")[unit * 2 : unit * 2 + 2], "little")
            _send(_key(0, code, UNICODE), _key(0, code, UNICODE | KEYUP))


def _press(keys: str) -> None:
    """`ctrl+shift+t`, `enter`, `alt+left`: modifiers down in order, released in reverse."""
    if (bad := _unsendable(keys)) is not None:
        raise ValueError(f"{bad!r} is not a printable key")
    vks = []
    for part in keys.lower().split("+"):
        if part in VK:
            vks.append(VK[part])
        elif len(part) == 1:
            vk = win32.user32().VkKeyScanW(ord(part)) & 0xFF
            if vk == 0xFF:
                raise ValueError(f"unknown key {part!r}")
            vks.append(vk)
        else:
            raise ValueError(f"unknown key {part!r}")
    _send(*[_key(v) for v in vks], *[_key(v, flags=KEYUP) for v in reversed(vks)])


class WindowsDesktop:
    """Real input. The live UIA element of each node of the last `read()` is kept by node index (`perform` is called
    with a node of the read just made, so the map is current); nothing else is cached."""

    # The foreground window of the last read (`_read_fg`). A class attribute: a WindowsDesktop built without its
    # constructor (the tests, which make no COM automation) has it too, and nothing read means nothing to compare.
    _fg_read: int | None = None
    _acted = True  # an action ran since the last settle: the next one counts its quiet from its own start

    def __init__(self):
        self._els: list = []
        self._roots: dict[int, int] = {}  # root node index -> window handle
        self._nodes: list[Node] = []
        self._last: Observation | None = None
        # made here: the constructor runs on the screen thread (control.on_screen)
        self._ui, self._auto = uia._automation()
        self._settler: Settler | None = None

    def _read_fg(self, obs: Observation) -> Observation:
        self._last, self._nodes = obs, obs.nodes
        self._fg_read = win32.user32().GetForegroundWindow() or None
        return obs

    def read(self) -> Observation:
        return self._read_fg(uia.read(elements=self._els, roots=self._roots))

    def read_window(self, root: int) -> Observation:
        """The last read with the window whose root node is `root` read again; a full read when that window cannot be
        read alone, so the tree is never older than a full read would give."""
        obs = uia.read_window(self._last, self._els, self._roots, root) if self._last else None
        return self.read() if obs is None else self._read_fg(obs)

    def address(self) -> str | None:
        hwnd = win32.user32().GetForegroundWindow()
        return uia.address(hwnd) if hwnd and self._is_browser() else None

    def app(self) -> str:
        name = uia.foreground_app()  # credentials name Windows apps by image name (`chrome.exe`), uia by stem
        return f"{name}.exe" if name else ""

    def settle(self, final: bool) -> None:
        if self._settler is None:
            self._settler = Settler()
        again, self._acted = not self._acted, False
        if final:  # right after the last action's own settle: its quiet time is part of this one
            self._settler.wait(SETTLE_FINAL_QUIET_MS, SETTLE_FINAL_MAX_MS, again)
        else:
            self._settler.wait(SETTLE_QUIET_MS, SETTLE_MAX_MS, again)

    def own_foreground(self) -> bool:
        return win32.window_pid(win32.user32().GetForegroundWindow()) == os.getpid()

    def end_session(self):
        """A session is over (any thread, no COM): its settle waits end now. Returns what removes the UI event
        handlers, to run on the screen thread after the action it may be in; the next session settles with a new one."""
        settler, self._settler = self._settler, None
        if settler:
            settler.stop()
            return settler.close
        return None

    def _is_browser(self) -> bool:
        return uia.foreground_app() in uia.BROWSERS

    def _pattern(self, node: Node, name: str):
        iface = {
            "invoke": self._ui.IUIAutomationInvokePattern,
            "value": self._ui.IUIAutomationValuePattern,
            "scroll": self._ui.IUIAutomationScrollPattern,
            "expand": self._ui.IUIAutomationExpandCollapsePattern,
            "select": self._ui.IUIAutomationSelectionItemPattern,
            "toggle": self._ui.IUIAutomationTogglePattern,
        }[name]
        raw = self._els[node.i].GetCurrentPattern(PATTERN_IDS[name])
        return raw.QueryInterface(iface) if raw else None

    @staticmethod
    def _center(node: Node) -> tuple[int, int]:
        left, top, right, bottom = node.rect
        return (left + right) // 2, (top + bottom) // 2

    def _by_pattern(self, node: Node | None, name: str, use) -> bool:
        """Run `use(pattern)`; False when the element has no such pattern or it failed (the caller falls back)."""
        try:
            if node is None:
                return False
            p = self._pattern(node, name)
            if p is None:
                return False
            use(p)
            return True
        except Exception:  # noqa: BLE001 - COMError: not supported now, or refused
            return False

    def _check_typed(self, node: Node | None, action: Action, fg: int) -> None:
        """Typed text goes only to the foreground window, on a site its owner allowed; checked again after any click."""
        t = action.typed
        assert t is not None, "only typed actions are checked"
        verdict = site_allowed(self.address(), self.app(), t.apps, t.sites)
        if win32.user32().GetForegroundWindow() != fg or verdict != "ok":
            raise PermissionError("typing refused")
        if node is None:
            self._field_guard(None, t.part)()
        elif not field_ok(node, t.part):
            raise FieldRefused(t.part)
        elif self._roots.get(root_of(self._nodes, node.i)) != fg:
            raise PermissionError("target is not in the foreground window")

    def in_app(self, i: int) -> bool:
        """Whether node `i` is in the foreground window, the rule `_check_typed` puts on a typed target: a keypad key
        another window draws over this one is never pressed."""
        return self._roots.get(root_of(self._nodes, i)) == win32.user32().GetForegroundWindow()

    def _focus_state(self, node: Node | None) -> tuple[bool, bool]:
        """The element that has keyboard focus now: (it is a password field, it is `node`'s element)."""
        el = self._auto.GetFocusedElement()
        same = node is not None and bool(self._auto.CompareElements(el, self._els[node.i]))
        return bool(el.CurrentIsPassword), same

    def _field_guard(self, node: Node | None, part: str):
        """A check run before every typed character: the focused element must be the target (when there is one) and a
        password field exactly when the part is the password."""

        def check() -> None:
            is_password, is_target = self._focus_state(node)
            if (node is not None and not is_target) or is_password != (part == "password"):
                raise FieldRefused(part)

        return check

    def _focus(self, node: Node) -> None:
        try:
            self._els[node.i].SetFocus()
        except Exception:  # noqa: BLE001 - COMError: not focusable, click it instead
            _click_at(*self._center(node))

    def _window_of(self, node: Node | None) -> int:
        """The window a window action acts on: the target's root window, else the foreground window."""
        if node is not None:
            if (hwnd := self._roots.get(root_of(self._nodes, node.i))) is None:
                raise WindowRefused("the target's window is unknown")  # never another window than the target's
            return hwnd
        return win32.user32().GetForegroundWindow()

    def _is_clarks(self, hwnd: int) -> bool:
        """Clark's own window: this process's (the border, notices), the Clark app's, or a toast host showing a Clark
        toast now (the next toast comes in the same window). A toast host whose content cannot be read may show one, so
        it counts too."""
        if win32.window_pid(hwnd) == os.getpid() or (app := uia.app_of(hwnd)) == CLARK_APP:
            return True
        if app not in TOAST_HOSTS:
            return False
        shown = uia.names(hwnd)
        return not any(shown[1:]) or any("Clark" in name for name in shown)  # [0] is the host itself, not its toast

    def _refuse_own(self, node: Node | None, action: Action) -> None:
        """Clark never operates Clark: its Approve buttons and settings are the owner's. Checked on the window of the
        target, the one under every point pressed (a card may lie over the target) and the one that gets the keys,
        also when the action names a target it does not use.
        What leaves its app (`home`, `open_app`, `open_link`, `focus` on another window) runs."""
        op, hwnds = action.op, []
        if op in WINDOW_OPS:
            hwnds = [self._window_of(node)]
        elif node is not None:
            hwnds = [self._roots.get(root_of(self._nodes, node.i), 0), win32.window_at(*self._center(node))]
        if op in ("key", "type", "back"):
            hwnds.append(win32.user32().GetForegroundWindow())
        elif op in ("click_at", "drag") or (op == "long_press" and node is None):
            points = [(action.x, action.y)] + ([(action.x2, action.y2)] if op == "drag" else [])
            hwnds += [win32.window_at(*_point(x, y)) for x, y in points]
        opened = op == "open_app" and (action.app or "").lower().removesuffix(".exe").strip() == CLARK_APP
        if opened or any(self._is_clarks(h) for h in hwnds if h):
            raise WindowRefused(f"Clark will not {op} its own window")

    def perform(self, node: Node | None, action: Action, pause: Callable[[float], object] | None = None) -> None:
        op = action.op
        self._acted = self._acted or op not in ("look", "wait")
        shield.let_through()  # else it is the window under every point
        self._refuse_own(node, action)
        if op in WINDOW_OPS:
            window_op(win32.user32(), self._window_of(node), action)
            return
        if op == "open_link":
            if action.url is None or not link_ok(action.url):
                raise ValueError("open_link takes http and https URLs only")
            os.startfile(action.url)  # ShellExecute opens the default browser
            return
        text = action.typed.value if action.typed else action.text
        if op == "open_app" and not app_name_ok(action.app):
            raise ValueError("app name refused")
        fg = win32.user32().GetForegroundWindow()
        # Keys and text go to the foreground window, which need not be the one the screen was read in: a dialog that
        # closed in between hands them to the window behind it (2026-12-25 09:05 and 2026-12-27 00:50, where a path
        # and its Enter were sent into a terminal session as a message). `type` with a target is guarded instead by
        # `_check_typed` and `_field_guard`, which hold the focused element to that target.
        # ponytail: the read of a `wait_text` poll moves the baseline with it; a baseline kept only for the
        # observation the model was shown needs the loop to say which read is that one.
        sends_to_foreground = op in ("key", "back") or (op == "type" and node is None)
        if sends_to_foreground and self._fg_read is not None and self._fg_read != fg:
            raise WindowRefused(f"{op} would go to another window than the one the screen was read in")

        def focus_kept():
            if win32.user32().GetForegroundWindow() != fg:
                raise PermissionError("focus changed")

        field = self._field_guard(node, action.typed.part) if action.typed else None

        def guard():
            focus_kept()
            if field:
                field()

        if action.typed:
            self._check_typed(node, action, fg)
        if op in NODE_OPS:
            if node is None:
                raise ValueError(f"{op} needs an element")
            cx, cy = self._center(node)
        if op == "click":
            if not self._by_pattern(node, "invoke", lambda p: p.Invoke()):
                _click_at(cx, cy)
        elif op == "double_click":
            _click_at(cx, cy, times=2)
        elif op == "right_click":
            _click_at(cx, cy, RDOWN, RUP)
        elif op == "set_text":
            if not self._by_pattern(node, "value", lambda p: p.SetValue(text or "")):
                _click_at(cx, cy)
                if action.typed:
                    self._check_typed(node, action, fg)
                if self._is_clarks(win32.user32().GetForegroundWindow()):  # the click did not bring the target forward
                    raise WindowRefused("Clark will not type into its own window")
                _press("ctrl+a")
                _type(text or "", guard)
        elif op == "toggle":
            if not self._by_pattern(node, "toggle", lambda p: p.Toggle()):
                _click_at(cx, cy)
        elif op == "expand":

            def flip(p):
                p.Collapse() if p.CurrentExpandCollapseState == 1 else p.Expand()  # 1 = Expanded

            if not self._by_pattern(node, "expand", flip):
                _click_at(cx, cy)
        elif op == "select":
            if not self._by_pattern(node, "select", lambda p: p.Select()):
                _click_at(cx, cy)
        elif op == "scroll":
            direction = action.direction or "down"
            h, v = SCROLL[direction]
            if not self._by_pattern(node, "scroll", lambda p: p.Scroll(h, v)):
                _send(_move_to(cx, cy))
                vertical = direction in ("up", "down")
                delta = 120 if direction in ("up", "right") else -120
                _send(_mouse(WHEEL if vertical else HWHEEL, data=delta))
        elif op == "type":
            if node is not None:
                self._focus(node)  # else the text goes wherever the focus is
                if action.typed:
                    self._check_typed(node, action, fg)
                elif self._roots.get(root_of(self._nodes, node.i)) != win32.user32().GetForegroundWindow():
                    # The same rule `_check_typed` holds a credential to: focusing a background element can fail
                    # quietly, and the text would then go to the window in front of it.
                    raise WindowRefused("type would go to another window than the target's")
            _type(text or "", guard)
        elif op == "key":
            _press(action.keys or "")
        elif op == "click_at":
            _click_at(*_point(action.x, action.y))
        elif op == "drag":
            _send(_move_to(*_point(action.x, action.y)), _mouse(LDOWN))
            _send(_move_to(*_point(action.x2, action.y2)), _mouse(LUP))
        elif op == "long_press":
            x, y = self._center(node) if node is not None else _point(action.x, action.y)
            _send(_move_to(x, y))
            _send(_mouse(LDOWN))
            try:
                (pause or time.sleep)((action.ms or LONG_PRESS_MS) / 1000)
            finally:
                _send(_mouse(LUP))  # the button never stays down
        elif op == "open_app":
            os.startfile(action.app or "")  # ShellExecute: a program name, a path, or shell:AppsFolder\<AUMID>
        elif op == "back":
            _press("alt+left")
        elif op == "home":
            _press("win+d")  # show the desktop
        elif op == "wait":
            time.sleep((action.ms or 0) / 1000)
        elif op == "look":
            pass  # nothing to do, the batch observes at its end
        else:
            raise ValueError(f"{op} is not supported on Windows yet")
