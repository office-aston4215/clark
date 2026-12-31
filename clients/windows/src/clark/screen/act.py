"""Windows actions, the policy: `run_batch` runs a model's batch against any `Desktop` (a fake in tests;
`desktop.WindowsDesktop` is the real one). `replay_step` finds a recipe step's element.
A `typed` value is only ever handed to `Desktop.perform`: it is in no result, detail, log or exception text."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Literal, Protocol
from urllib.parse import urlsplit

from clark.common.credentials import DIGITS, digits_only, site_allowed
from clark.protocol.contracts import Action, ActResult, Node, Observation, Snapshot, Typed
from clark.protocol.device import URL_ILLEGAL, WAIT_TEXT_POLL_MS
from clark.protocol.tree import Locator, find, locator


class Desktop(Protocol):
    def read(self) -> Observation: ...
    def read_window(self, root: int) -> Observation: ...  # the last read with window `root` read again
    def perform(self, node: Node | None, action: Action, pause: Callable[[float], object] | None = None) -> None: ...
    # node: the fresh target, None without one; pause: how `long_press` holds (the session's end cuts it short)
    def address(self) -> str | None: ...
    def app(self) -> str: ...
    def in_app(self, i: int) -> bool: ...  # node `i` is in the foreground window (Kotlin `Phone.inApp`)
    def settle(self, final: bool) -> None: ...  # wait until the screen stops changing (settle.py)
    def own_foreground(self) -> bool: ...  # the foreground window belongs to this process (the border, notices)


_KEY_NAMES = {"del": "delete", "escape": "esc", "windows": "win"}


def normalized(keys: str) -> frozenset[str]:
    parts = (p.strip().lower() for p in keys.split("+"))
    return frozenset(_KEY_NAMES.get(p, p) for p in parts if p)


def _unsendable(keys: str) -> str | None:
    """A single-character part that is a control character or whitespace: `VkKeyScanW` maps ESC (0x1B) to VK_ESCAPE,
    so such a part could build a refused chord under another name. `_press` rejects it and `blocked` names it."""
    return next((p for p in keys.split("+") if len(p) == 1 and (not p.isprintable() or p.isspace())), None)


def blocked(keys: str, own_foreground: bool) -> bool:
    """Any chord with F23 (the Copilot key, LWin+LShift+F23) is refused; `alt+f4` only while the foreground window
    is Clark's own (its border, its notices). The owner allowed win+l, ctrl+alt+delete and ctrl+shift+esc."""
    if _unsendable(keys):
        return True
    held = normalized(keys)
    return "f23" in held or (own_foreground and {"alt", "f4"} <= held)


def field_ok(node: Node | None, part: str) -> bool:
    """A password goes only into a password field; a user name or code never does. No node: only a password is
    refused (a field not known to be one)."""
    if part == "password":
        return node is not None and "password" in node.states
    return node is None or "password" not in node.states


def focused_node(nodes: list[Node]) -> Node | None:
    return next((n for n in nodes if "focused" in n.states), None)


def _field_detail(part: str) -> str:
    return (
        "the password goes only into a password field"
        if part == "password"
        else f"a {part} never goes into a password field"
    )


class FieldRefused(PermissionError):
    """Typing refused because the field that would take it is of the wrong kind; `run_batch` stops `wrong_field`."""

    def __init__(self, part: str):
        super().__init__(_field_detail(part))
        self.part = part


def keypad_ok(node: Node | None) -> bool:
    """Whether a keypad entry may run with `node` holding the keyboard focus. Refused while a field that would show
    the value has it: the key presses would land in it. A PIN screen has no focused field at all, which is why
    `field_ok` (it refuses a password without one) cannot decide this. Kotlin's `keypadOk` is the same rule."""
    if node is None or "password" in node.states:
        return True
    return not (node.role == "edit" or "set_text" in node.actions)


_DIGIT_SET = frozenset(DIGITS)  # not `in DIGITS`: the empty slice of a one-character name is a substring of it
# After each key, as the phone unlock's PIN_DIGIT_MS: a pad that redraws (a scrambled one) is read again after it.
KEYPAD_DIGIT_MS = 200
NO_KEYPAD = "the screen has no number keypad"  # never says which digit is missing
KEYPAD_DIGITS = "a keypad presses digit keys only"
KEYPAD_MOVED = "the app in front changed during the keypad entry"
KEYPAD_NEEDS_CREDENTIAL = "keypad enters a stored credential only"


def digit_keys(nodes: list[Node]) -> dict[str, int] | None:
    """A whole 0-9 keypad on this screen: digit -> the one element that presses it. None when any digit has no key or
    more than one, so a pad is never guessed at (Unlock.kt `bouncer` reads the lock screen's by the same rule). A key
    is named "5", or "5 JKL" with its letters, never "56"; Android puts a key's content-description in the name and
    UIA its Name. Kotlin's `digitKeys` is the same rule."""
    keys = {}
    for digit in DIGITS:
        hits = [n.i for n in nodes if _digit_key(n, digit)]
        if len(hits) != 1:
            return None
        keys[digit] = hits[0]
    return keys


def _digit_key(n: Node, digit: str) -> bool:
    name = n.name.strip()
    return "click" in n.actions and name[:1] == digit and name[1:2] not in _DIGIT_SET


class KeypadRefused(RuntimeError):
    """A keypad entry refused with a fixed reason; `run_batch` stops `failed` with it as the detail. It never holds a
    digit of the value."""


def _enter_keypad(desktop: Desktop, typed: Typed | None) -> None:
    """Press `typed.value` on the screen's own number keypad, one key per digit. The screen is read again before every
    key, so a scrambled pad laid out anew for each press is still followed, and the site and the focused field are
    checked again with it: the rest of the value never lands in an app that came to the front mid-entry. Nothing this
    raises, returns or hands to `perform` holds a digit of the value."""
    if typed is None:
        raise KeypadRefused(KEYPAD_NEEDS_CREDENTIAL)
    if not digits_only(typed.value):
        raise KeypadRefused(KEYPAD_DIGITS)
    for digit in typed.value:
        nodes = desktop.read().nodes
        if site_allowed(desktop.address(), desktop.app(), typed.apps, typed.sites) != "ok":
            raise KeypadRefused(KEYPAD_MOVED)
        if not keypad_ok(focused_node(nodes)):
            raise FieldRefused(typed.part)
        # the foreground window's own keys only: an app with an overlay permission can draw a whole pad over this one
        keys = digit_keys([n for n in nodes if desktop.in_app(n.i)])
        if keys is None:
            raise KeypadRefused(NO_KEYPAD)
        key = next(n for n in nodes if n.i == keys[digit])
        desktop.perform(key, Action(op="click", target=key.i))  # a plain press: no value reaches the desktop
        time.sleep(KEYPAD_DIGIT_MS / 1000)


def link_ok(url: str | None) -> bool:
    """`open_link` opens only an http or https URL with a host; no file, script or app scheme, and no character that is
    not legal in a URL (a default browser registered as `"%1"` would split a URL at a `"`). Kotlin `linkOk` is the same
    rule; contracts/device/link_cases.json tests both."""
    if not url or not url.isprintable() or any(c.isspace() or c in URL_ILLEGAL for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


NODE_OPS = frozenset({"click", "double_click", "right_click", "set_text", "toggle", "expand", "select", "scroll"})
# every op but look, wait and wait_text changes the screen: the batch settles after each
CHANGES_SCREEN = NODE_OPS | {
    "type",
    "key",
    "click_at",
    "drag",
    "open_app",
    "back",
    "home",
    "focus",
    "minimize",
    "maximize",
    "restore",
    "close",
    "move",
    "resize",
    "open_link",
    "long_press",
    "keypad",
}
WINDOW_OPS = frozenset({"focus", "minimize", "maximize", "restore", "close", "move", "resize"})


class WindowRefused(RuntimeError):
    """An action refused with a fixed reason (no typed value in it); `run_batch` stops `failed` with it as detail."""


def _shown_text(n: Node) -> str:
    """The text of a node `wait_text` may match: its name, and its value unless the model could have typed it (an
    editable field: role `edit` or a `set_text` action) or it is a password. Kotlin's `shownText` is the same rule."""
    typed = n.role == "edit" or "set_text" in n.actions or "password" in n.states
    return n.name if typed or n.value is None else f"{n.name}\n{n.value}"


def _wait_text(desktop: Desktop, text: str, seconds: float) -> bool:
    """Read the screen every `WAIT_TEXT_POLL_MS` until a node's name or value holds `text` (any case), at most
    `seconds`. The session's end stops it through `desktop.read()`."""
    needle, end = text.lower(), time.monotonic() + seconds
    while True:
        if any(needle in _shown_text(n).lower() for n in desktop.read().nodes):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(WAIT_TEXT_POLL_MS / 1000)


def _snapshot(o: Observation) -> Snapshot:
    return Snapshot(app=o.app, host=o.host, nodes=o.nodes, screenshot=o.screenshot, width=o.width, height=o.height)


def app_name_ok(name: str | None) -> bool:
    """A bare program or app name (`notepad`, `calc.exe`, `Google Chrome`) or `shell:AppsFolder\\<AUMID>`; no path,
    no URL, no `..`."""
    if not name or ".." in name:
        return False
    return bool(re.fullmatch(r"[\w .+\-]+", name) or re.fullmatch(r"shell:AppsFolder\\[\w.!\-]+", name))


def _scrub(snap: Snapshot, secrets: list[str], targets: list[int]) -> Snapshot:
    """Blank the value of every node holding a typed value (or being a typed target): a field can echo what was typed.
    A name holding it is blanked too: a PIN screen shows what it took in a plain element, whose text Android reports
    as the name and never as a value (Nodes.kt `toNodes`), so a value-only scrub would hand it to the model."""
    nodes = []
    for n in snap.nodes:
        update = {}
        if n.value is not None and (n.i in targets or any(s in n.value for s in secrets)):
            update["value"] = None
        if any(s in n.name for s in secrets):
            update["name"] = ""
        nodes.append(n.model_copy(update=update) if update else n)
    return snap.model_copy(update={"nodes": nodes})


def root_of(nodes: list[Node], i: int) -> int:
    """The index of the window root above node `i`."""
    by_i = {n.i: n for n in nodes}
    while (parent := by_i[i].parent) is not None:
        i = parent
    return i


def _windows(nodes: list[Node]) -> list[int]:
    return [n.i for n in nodes if n.parent is None]


def run_batch(desktop: Desktop, seq: int, actions: list[Action], last: Observation) -> ActResult:
    """Run `actions` in order; stop at the first that cannot run safely. Observes once, at the end. `last` is the
    observation the indices in `actions` refer to.

    Before a targeted action only the target's window is read again, and only when the screen may have
    changed since it was read: an action ran (any but `look`), or this batch has not read that window yet (the model's
    thinking time passed). A window that cannot be read alone is read in full, as before. `clean` holds the windows
    (by their order, which a re-read keeps) read since the last action; `seen` is the working observation."""
    done, stop, detail, changed = 0, None, None, False
    seen, clean, lag = last, set(), False  # lag: a full read was made that `seen` does not hold
    secrets = [a.typed.value for a in actions if a.typed and a.typed.value]
    known = {x.i for x in last.nodes}
    typed_locs = [locator(last.nodes, a.target) for a in actions if a.typed and a.target in known]
    for a in actions:
        n = None
        if a.target is not None:
            if a.target not in known:  # an index the observation never had
                stop, detail = "not_found", f"target {a.target} is not in the last observation"
                break
            loc = locator(last.nodes, a.target)
            near = find(seen.nodes, loc)  # the target in the working observation
            if not near or lag:  # not there, or the desktop was read in full since: a full read decides
                fresh, lag = desktop.read(), False
                clean = set(range(len(_windows(fresh.nodes))))
            else:
                root = root_of(seen.nodes, a.target if a.target in near else near[0])
                win = _windows(seen.nodes).index(root)
                if win in clean:
                    fresh = seen
                else:
                    fresh = desktop.read_window(root)
                    whole = len(_windows(fresh.nodes)) != len(_windows(seen.nodes))  # it fell back to a full read
                    clean = set(range(len(_windows(fresh.nodes)))) if whole else {*clean, win}
            seen = fresh
            hits = find(fresh.nodes, loc)
            by_i = {x.i: x for x in fresh.nodes}
            if not hits:
                stop, detail = "not_found", f"target {a.target} is gone"
                break
            if len(hits) > 1 and a.target not in hits:
                stop, detail = "not_found", f"target {a.target} is ambiguous"
                break
            n = by_i[a.target if a.target in hits else hits[0]]
            if a.expect and (n.role, n.name) != (a.expect.role, a.expect.name):
                stop, detail = "mismatch", f"target {a.target} is now {n.role} {n.name!r}"
                break
        if a.op == "key" and blocked(a.keys or "", desktop.own_foreground()):
            stop, detail = "blocked", f"key combination refused: {a.keys}"
            break
        if a.typed:
            verdict = site_allowed(desktop.address(), desktop.app(), a.typed.apps, a.typed.sites)
            if verdict != "ok":
                stop, detail = verdict, f"typing refused: {verdict}"
                break
            if a.target is None:
                lag = True  # this read renumbers the desktop's own state, not `seen`
            # a keypad has no field to check here: it checks the focus itself, before every key
            if a.op != "keypad" and not field_ok(
                n if a.target is not None else focused_node(desktop.read().nodes), a.typed.part
            ):
                stop, detail = "wrong_field", _field_detail(a.typed.part)
                break
        if a.op == "open_app" and not app_name_ok(a.app):
            stop, detail = "failed", "app name refused"
            break
        try:
            if a.op == "wait_text":
                lag = True  # its polling reads are full reads
                if not a.text or a.seconds is None:
                    raise WindowRefused("wait_text needs text and seconds")
                if not _wait_text(desktop, a.text, a.seconds):
                    stop, detail = "not_found", f"text did not appear within {a.seconds:g} s"
                    break
            elif a.op == "keypad":
                lag = True  # it reads the whole screen before every key
                _enter_keypad(desktop, a.typed)
            else:
                desktop.perform(n, a)
        except KeypadRefused as e:
            stop, detail = "failed", str(e)
            break
        except WindowRefused as e:
            stop, detail = "failed", str(e)
            break
        except FieldRefused as e:  # focus moved to the wrong kind of field: nothing more is typed
            stop, detail = "wrong_field", _field_detail(e.part)
            break
        except Exception as e:  # noqa: BLE001 - any failure of the input layer stops the batch
            stop = "failed"
            detail = type(e).__name__ if a.typed else f"{type(e).__name__}: {e}"  # the typed value may be in e
            break
        done += 1
        if a.op != "look":
            clean = set()  # anything that ran may have changed any window
        if a.op in CHANGES_SCREEN:
            changed = True
            desktop.settle(False)
    if changed:
        desktop.settle(True)  # the screen the model sees is the settled one
    snap = _snapshot(desktop.read())
    if secrets or typed_locs:
        targets = [i for loc in typed_locs for i in find(snap.nodes, loc)]
        snap = _scrub(snap, secrets, targets)
    return ActResult(seq=seq, done=done, stop=stop, detail=detail, observation=snap)


def replay_step(nodes: list[Node], step: dict) -> int | Literal["handover"]:
    """The one element a recipe step's `locator` (a `Locator` as a dict) matches; none or several: hand over."""
    hits = find(nodes, Locator(**step["locator"]))
    return hits[0] if len(hits) == 1 else "handover"
