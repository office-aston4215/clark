"""Windows observation through UI Automation (comtypes): one cache request per window, so a read is one cross-process
round trip per window instead of one per property. `to_nodes` and `splice` are pure (tests feed them fake elements)."""

from __future__ import annotations

import ctypes
import functools
import threading
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlparse

from clark.protocol.contracts import Node, NodeState, Observation
from clark.screen import capture, win32

# UIA property ids (UIAutomationClient.h); the checked-in values are verified against comtypes' generated module
# by `test_uia_property_ids_match_comtypes` on Windows.
VALUE, IS_PASSWORD, TOGGLE_STATE, EXPAND_STATE, SELECTED = 30045, 30019, 30086, 30070, 30079
CLASS_NAME, AUTOMATION_ID, VALUE_READ_ONLY = 30012, 30011, 30046
CONTROL_TYPE, DOCUMENT = 30003, 50030  # UIA_ControlTypePropertyId, UIA_DocumentControlTypeId (web content)
# availability property id -> the action it gives (names are `Action.op` values)
PATTERNS = {30031: "click", 30041: "toggle", 30028: "expand", 30043: "set_text", 30036: "select", 30034: "scroll"}
# ponytail: every property of every element is cached; narrow this if a read is measured slow on big windows.
CACHED = [VALUE, VALUE_READ_ONLY, IS_PASSWORD, TOGGLE_STATE, EXPAND_STATE, SELECTED, *PATTERNS]

ROLES = {  # UIA_*ControlTypeId 50000..50040, in order
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tab",
    50019: "tabitem",
    50020: "text",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
    50039: "semanticzoom",
    50040: "appbar",
}
BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi"}  # programs whose address bar is known
BROWSER_ADDRESS_BARS = ("OmniboxViewViews", "urlbar-input")  # Chrome and Edge class name, Firefox automation id
# A PIP window's title: English Chrome and Edge, Korean Chrome, Korean Edge; read from this PC's Chrome 158 and Edge
# 158 locale packs (en-US.pak, ko.pak). Firefox is not installed here, so its title is not listed (not verified).
PIP_TITLES = {"Picture in picture", "PIP 모드", "화면 속 화면"}


def _prop(el, prop_id):
    try:
        return el.GetCachedPropertyValue(prop_id)
    except Exception:  # noqa: BLE001 - COMError: not cached or not supported
        return None


def _flag(el, prop_id) -> bool:
    return _prop(el, prop_id) is True


def _children(el):
    try:
        arr = el.GetCachedChildren()
    except Exception:  # noqa: BLE001 - COMError: children not cached
        return []
    return [arr.GetElement(k) for k in range(arr.Length)] if arr else []


def _node(el, i: int, parent: int | None) -> Node:
    # every property read is a COM call: a pattern's own properties are read only on an element that has the pattern
    is_password = bool(el.CachedIsPassword)
    actions = [a for pid, a in PATTERNS.items() if _flag(el, pid)]
    value = _prop(el, VALUE) if "set_text" in actions else None
    if "set_text" in actions and _prop(el, VALUE_READ_ONLY) is not False:
        actions.remove("set_text")  # read-only (or unknown) value: it can be read, not set
    r = el.CachedBoundingRectangle
    flags: tuple[tuple[NodeState, bool], ...] = (
        ("disabled", not el.CachedIsEnabled),
        ("checked", "toggle" in actions and _prop(el, TOGGLE_STATE) == 1),
        ("selected", "select" in actions and _flag(el, SELECTED)),
        ("expanded", _prop(el, EXPAND_STATE) == 1),
        ("focused", bool(el.CachedHasKeyboardFocus)),
        ("password", is_password),
        ("offscreen", bool(el.CachedIsOffscreen)),
    )
    states: list[NodeState] = [s for s, on in flags if on]
    return Node(
        i=i,
        parent=parent,
        role=ROLES.get(el.CachedControlType, "custom"),
        name=el.CachedName or "",
        value=None if is_password or not isinstance(value, str) else value,
        states=states,
        rect=(r.left, r.top, r.right, r.bottom),
        rid=el.CachedAutomationId or None,
        actions=actions,
    )


def to_nodes(roots: list, start: int = 0, elements: list | None = None) -> list[Node]:
    """Cached element trees to `Node`s in document order, indices from `start`; each root has parent None. `elements`,
    when given, gets each node's element appended in the same order (node `i` is `elements[i - start]`)."""
    nodes: list[Node] = []
    stack: list[tuple[Any, int | None]] = [(el, None) for el in reversed(roots)]
    while stack:
        el, parent = stack.pop()
        i = start + len(nodes)
        nodes.append(_node(el, i, parent))
        if elements is not None:
            elements.append(el)
        stack.extend((c, i) for c in reversed(_children(el)))
    return nodes


_owner: int | None = None  # the screen thread: set by `bind_screen_thread`, else the thread of the first use


def bind_screen_thread() -> None:
    """Called on the screen thread when it starts: from then on no other thread may use the client, even first."""
    global _owner
    _owner = threading.get_ident()


@functools.cache
def _client():
    import comtypes.client

    comtypes.client.GetModule("UIAutomationCore.dll")
    import comtypes.gen.UIAutomationClient as ui  # pyright: ignore[reportMissingImports] - generated by GetModule above

    return ui, comtypes.client.CreateObject(ui.CUIAutomation, interface=ui.IUIAutomation)


def _automation():
    """The process's one UI Automation client, made on first use. Thread affinity: it is created and used only
    on the screen thread (`control.SCREEN`); a call from any other thread raises instead of sharing a COM object
    across threads."""
    global _owner
    me = threading.get_ident()
    if _owner not in (None, me):
        raise RuntimeError("the UI Automation client belongs to the screen thread")
    client = _client()
    _owner = me
    return client


def _request(ui, auto, scope: int, props: list[int]):
    req = auto.CreateCacheRequest()
    for p in props:
        req.AddProperty(p)
    for p in (
        ui.UIA_NamePropertyId,
        ui.UIA_ControlTypePropertyId,
        ui.UIA_AutomationIdPropertyId,
        ui.UIA_BoundingRectanglePropertyId,
        ui.UIA_IsEnabledPropertyId,
        ui.UIA_HasKeyboardFocusPropertyId,
        ui.UIA_IsOffscreenPropertyId,
        ui.UIA_IsPasswordPropertyId,
    ):
        req.AddProperty(p)
    req.TreeScope = scope
    req.TreeFilter = auto.ControlViewCondition
    return req


def _top_windows() -> list[int]:
    """Handles to read: the foreground window, the taskbar and open menus (class #32768). A picture-in-picture window
    is never read."""
    user32 = win32.user32()

    def menu(hwnd) -> bool:
        buf = ctypes.create_unicode_buffer(64)
        return bool(user32.GetClassNameW(hwnd, buf, 64)) and buf.value == "#32768"

    found = [h for h in (user32.GetForegroundWindow(), user32.FindWindowW("Shell_TrayWnd", None)) if h]
    found += [h for h in win32.visible_windows() if menu(h)]
    return [h for h in dict.fromkeys(found) if not is_pip(h)]


def foreground_app() -> str:
    """The foreground window's program, lower case without `.exe` (`notepad`); empty when there is none."""
    return app_of(win32.user32().GetForegroundWindow())


def _title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    win32.user32().GetWindowTextW(hwnd, buf, 256)
    return buf.value


def is_pip(hwnd: int) -> bool:
    """A browser's picture-in-picture window: never read (`pip.stash` moves it off screen)."""
    return _title(hwnd) in PIP_TITLES and app_of(hwnd) in BROWSERS


def app_of(hwnd: int) -> str:
    """A window's program, lower case without `.exe` (`notepad`); empty when it cannot be read."""
    return PureWindowsPath(win32.image_name(win32.window_pid(hwnd))).stem


@dataclass
class BarCandidate:
    """An element that looks like the address bar. `in_document`: it sits inside web content (a page can give any
    element the bar's id or class); `focused`: it has keyboard focus, so its text may be an unsubmitted edit."""

    in_document: bool
    focused: bool
    text: str | None


def _host(text: str) -> str | None:
    return urlparse(text if "://" in text else f"https://{text}").hostname


def bar_host(candidates: list[BarCandidate], doc_url: str | None) -> str | None:
    """The host of the page the browser has loaded: the top-level document's URL (a bar keeps unsubmitted text after
    focus leaves it, so bar text alone is never trusted). Web content is never read as the bar; a bar being edited, or
    one whose host differs from the document's (edited), gives no address; a missing document URL gives none."""
    page = _host(doc_url) if doc_url else None
    if page is None:
        return None
    for c in candidates:
        if c.in_document:
            continue
        if c.focused or not c.text:
            return None
        shown = _host(c.text)
        if (shown or "").removeprefix("www.") != page.removeprefix("www."):
            return None
        break
    return page


def _in_document(auto: Any, el: Any, root: Any) -> bool:
    """Whether `el` has a Document (web content) ancestor below `root`."""
    walker = auto.ControlViewWalker
    while True:
        el = walker.GetParentElement(el)
        if not el or auto.CompareElements(el, root):  # comtypes gives a NULL pointer (falsy), not None
            return False
        if el.CurrentControlType == DOCUMENT:
            return True


def address(hwnd: int, ui: Any = None, auto: Any = None) -> str | None:
    """The host in a browser window's address bar, None when the window has none (not a browser, or not found).
    `ui` and `auto` reuse a caller's automation instance."""
    if auto is None:
        ui, auto = _automation()
    req = _request(ui, auto, ui.TreeScope_Element, [VALUE])
    root = auto.ElementFromHandle(hwnd)
    conds = [
        auto.CreatePropertyCondition(CLASS_NAME, BROWSER_ADDRESS_BARS[0]),
        auto.CreatePropertyCondition(AUTOMATION_ID, BROWSER_ADDRESS_BARS[1]),
    ]
    found = root.FindAllBuildCache(ui.TreeScope_Descendants, auto.CreateOrCondition(*conds), req)
    bars = []
    for i in range(found.Length):
        el = found.GetElement(i)
        text = _prop(el, VALUE)
        bars.append(
            BarCandidate(
                _in_document(auto, el, root), bool(el.CachedHasKeyboardFocus), text if isinstance(text, str) else None
            )
        )
    docs = root.FindAllBuildCache(ui.TreeScope_Descendants, auto.CreatePropertyCondition(CONTROL_TYPE, DOCUMENT), req)
    url = None
    for i in range(docs.Length):  # the top-level document (iframes are nested documents), by the page URL it exposes
        el = docs.GetElement(i)
        if not _in_document(auto, el, root):
            value = _prop(el, VALUE)
            url = value if isinstance(value, str) else None
            break
    return bar_host(bars, url)


def window_nodes(auto: Any, req: Any, hwnd: int, start: int, elements: list | None) -> list[Node] | None:
    """One window's subtree as nodes numbered from `start` (the root carries its monitor), its live elements appended
    to `elements`; None when the window is gone."""
    try:
        root = auto.ElementFromHandleBuildCache(hwnd, req)
    except Exception:  # noqa: BLE001 - the window closed
        return None
    tree = to_nodes([root], start=start, elements=elements)
    tree[0] = tree[0].model_copy(update={"monitor": capture.monitor_of(hwnd)})
    return tree


def names(hwnd: int) -> list[str]:
    """The names of a window's elements as they are now; empty when it cannot be read."""
    ui, auto = _automation()
    return [n.name for n in window_nodes(auto, _request(ui, auto, ui.TreeScope_Subtree, []), hwnd, 0, None) or []]


def splice(nodes: list[Node], elements: list, roots: dict[int, int], root: int, tree: list[Node], tree_els: list):
    """`nodes`, `elements` and `roots` (root index -> hwnd) with the window at index `root` replaced by `tree` (its
    nodes numbered from `root`). The windows after it are renumbered, `elements` and `roots` kept in step."""
    end = next((n.i for n in nodes[root + 1 :] if n.parent is None), len(nodes))
    delta = len(tree) - (end - root)
    later = [
        n.model_copy(update={"i": n.i + delta, "parent": None if n.parent is None else n.parent + delta})
        for n in nodes[end:]
    ]
    new_roots = {k if k <= root else k + delta: h for k, h in roots.items()}
    return [*nodes[:root], *tree, *later], [*elements[:root], *tree_els, *elements[end:]], new_roots


def read_window(last: Observation, elements: list, roots: dict[int, int], root: int) -> Observation | None:
    """`last` with the window whose root node is `root` read again and spliced in; `elements` and `roots` (as filled
    by `read`) are updated in place. None, nothing changed, when that window is not one a full read would list now
    (it closed, or the foreground moved) or cannot be read: the caller reads everything, as it always did."""
    hwnd = roots.get(root)
    if hwnd is None or hwnd not in _top_windows():
        return None
    ui, auto = _automation()
    tree_els: list = []
    tree = window_nodes(auto, _request(ui, auto, ui.TreeScope_Subtree, CACHED), hwnd, root, tree_els)
    if tree is None:
        return None
    nodes, els, new_roots = splice(last.nodes, elements, roots, root, tree, tree_els)
    elements[:] = els
    roots.clear()
    roots.update(new_roots)
    return last.model_copy(update={"nodes": nodes})


def read(elements: list | None = None, roots: dict | None = None) -> Observation:
    """The foreground window, the taskbar and open menus. `seq` is 0: the caller sets it.
    `elements` is cleared and filled with the live element of each node (`elements[node.i]`); `roots` likewise
    maps the index of each window's root node to its hwnd."""
    ui, auto = _automation()
    req = _request(ui, auto, ui.TreeScope_Subtree, CACHED)
    nodes: list[Node] = []
    if elements is not None:
        elements.clear()
    if roots is not None:
        roots.clear()
    for hwnd in _top_windows():
        start = len(nodes)
        tree = window_nodes(auto, req, hwnd, start, elements)
        if tree is None:  # the window closed since it was listed
            continue
        if roots is not None:
            roots[start] = hwnd
        nodes += tree
    fg = win32.user32().GetForegroundWindow()
    metrics = win32.user32().GetSystemMetrics
    app = foreground_app()
    host = address(fg, ui, auto) if fg and app in BROWSERS else None  # no tree search for other programs
    return Observation(
        app=app,
        host=host,
        nodes=nodes,
        screenshot=False,
        width=metrics(0),
        height=metrics(1),
        seq=0,
    )
