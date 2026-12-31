import subprocess
import sys
import threading
import time
import types
from types import SimpleNamespace

import pytest

from clark.protocol.contracts import Node, Observation
from clark.screen import uia


@pytest.fixture(autouse=True)
def unbound_screen_thread(monkeypatch):
    """Another test module's screen thread may have bound the client to itself; each test here starts unbound."""
    monkeypatch.setattr(uia, "_owner", None)


class Arr:
    def __init__(self, items):
        self.items, self.Length = items, len(items)

    def GetElement(self, k):
        return self.items[k]


class Fake:
    """The cached half of an IUIAutomationElement, enough for `to_nodes`."""

    def __init__(self, control_type=50000, name="", rid="", kids=(), props=None, **flags):
        self.CachedControlType, self.CachedName, self.CachedAutomationId = control_type, name, rid
        self.CachedBoundingRectangle = SimpleNamespace(left=1, top=2, right=3, bottom=4)
        self.CachedIsEnabled = flags.get("enabled", True)
        self.CachedHasKeyboardFocus = flags.get("focused", False)
        self.CachedIsOffscreen = flags.get("offscreen", False)
        self.CachedIsPassword = flags.get("password", False)
        self.kids, self.props = list(kids), props or {}

    def GetCachedChildren(self):
        return Arr(self.kids)

    def GetCachedPropertyValue(self, prop_id):
        if prop_id not in self.props:
            raise OSError("not cached")
        return self.props[prop_id]


def test_to_nodes_converts_a_cached_tree():
    box = Fake(
        50004, "Name", "nameBox", props={uia.VALUE: "Ada", 30043: True, 30046: False, uia.TOGGLE_STATE: 0}, focused=True
    )
    secret = Fake(50004, "PIN", props={uia.VALUE: "1234", 30043: True, 30046: False}, password=True)
    check = Fake(50002, "Agree", props={30041: True, uia.TOGGLE_STATE: 1, uia.EXPAND_STATE: 1}, enabled=False)
    root = Fake(50032, "Form", kids=[Fake(50033, kids=[box, secret]), check])
    nodes = uia.to_nodes([root, Fake(50033, "Taskbar")])
    assert [(n.i, n.parent, n.role, n.name) for n in nodes] == [
        (0, None, "window", "Form"),
        (1, 0, "pane", ""),
        (2, 1, "edit", "Name"),
        (3, 1, "edit", "PIN"),
        (4, 0, "checkbox", "Agree"),
        (5, None, "pane", "Taskbar"),
    ]
    assert (
        nodes[2].value == "Ada"
        and nodes[2].actions == ["set_text"]
        and nodes[2].rid == "nameBox"
        and nodes[2].states == ["focused"]
    )
    assert nodes[2].rect == (1, 2, 3, 4)
    assert nodes[3].value is None and nodes[3].states == ["password"]
    assert nodes[4].states == ["disabled", "checked", "expanded"] and nodes[4].actions == ["toggle"]
    assert uia.to_nodes([root], start=10)[1].parent == 10


def test_uia_property_ids_match_comtypes():
    ui, _ = uia._automation()
    assert uia.VALUE == ui.UIA_ValueValuePropertyId and uia.IS_PASSWORD == ui.UIA_IsPasswordPropertyId
    assert uia.TOGGLE_STATE == ui.UIA_ToggleToggleStatePropertyId
    assert uia.VALUE_READ_ONLY == ui.UIA_ValueIsReadOnlyPropertyId
    assert uia.EXPAND_STATE == ui.UIA_ExpandCollapseExpandCollapseStatePropertyId
    assert uia.SELECTED == ui.UIA_SelectionItemIsSelectedPropertyId
    assert uia.CLASS_NAME == ui.UIA_ClassNamePropertyId and uia.AUTOMATION_ID == ui.UIA_AutomationIdPropertyId
    assert PATTERNS_BY_NAME(ui) == uia.PATTERNS
    assert all(ui.UIA_ButtonControlTypeId + k in uia.ROLES for k in range(41))


def PATTERNS_BY_NAME(ui):
    return {
        ui.UIA_IsInvokePatternAvailablePropertyId: "click",
        ui.UIA_IsTogglePatternAvailablePropertyId: "toggle",
        ui.UIA_IsExpandCollapsePatternAvailablePropertyId: "expand",
        ui.UIA_IsValuePatternAvailablePropertyId: "set_text",
        ui.UIA_IsSelectionItemPatternAvailablePropertyId: "select",
        ui.UIA_IsScrollPatternAvailablePropertyId: "scroll",
    }


def test_address_bar_ignores_page_content_and_edits():
    page = uia.BarCandidate(in_document=True, focused=False, text="bank.com")  # <input id="urlbar-input">
    real = uia.BarCandidate(in_document=False, focused=False, text="https://evil.net/login")
    doc = "https://evil.net/login"
    assert uia.bar_host([page, real], doc) == "evil.net"  # the page's copy is never read
    assert uia.bar_host([page], doc) == "evil.net"  # no browser bar found: the loaded page decides
    editing = uia.BarCandidate(in_document=False, focused=True, text="bank.com")  # typed, not submitted
    assert uia.bar_host([editing], doc) is None
    assert uia.bar_host([], None) is None


def test_edited_bar_with_focus_elsewhere_is_site_unknown():
    edited = uia.BarCandidate(in_document=False, focused=False, text="bank.com")  # typed, then the page was clicked
    assert uia.bar_host([edited], "https://evil.net/") is None


def test_document_url_decides_when_it_matches_the_bar():
    # a browser may trim or keep www.
    bar = uia.BarCandidate(in_document=False, focused=False, text="www.bank.com/login")
    assert uia.bar_host([bar], "https://bank.com/login") == "bank.com"
    assert uia.bar_host([bar], "https://www.bank.com/login") == "www.bank.com"


def test_missing_document_url_is_site_unknown():
    bar = uia.BarCandidate(in_document=False, focused=False, text="bank.com")
    assert uia.bar_host([bar], None) is None
    assert uia.bar_host([bar], "") is None


def test_in_document_treats_a_null_pointer_as_the_end():
    class Null:
        def __bool__(self):
            return False

    class Walker:
        def GetParentElement(self, el):
            return Null()  # comtypes gives a NULL pointer, not None

    class Auto:
        ControlViewWalker = Walker()

        def CompareElements(self, a, b):
            raise AssertionError("a NULL pointer must not be compared")

    assert uia._in_document(Auto(), object(), object()) is False


def test_read_looks_for_the_address_bar_only_in_browsers(monkeypatch):
    calls = []
    monkeypatch.setattr(uia, "address", lambda hwnd, ui, auto: calls.append(hwnd) or "example.com")
    monkeypatch.setattr(uia, "_top_windows", list)
    monkeypatch.setattr(uia.win32.user32(), "GetForegroundWindow", lambda: 7, raising=False)
    monkeypatch.setattr(uia, "foreground_app", lambda: "notepad")
    assert uia.read().host is None and calls == []
    monkeypatch.setattr(uia, "foreground_app", lambda: "chrome")
    assert uia.read().host == "example.com" and calls == [7]


@pytest.mark.screen
def test_uia_reads_notepad():
    proc = subprocess.Popen(["notepad.exe"])
    try:
        for _ in range(50):  # up to 10 s for the window to take the foreground
            time.sleep(0.2)
            if uia.foreground_app() == "notepad":
                break
        obs = uia.read()
        assert obs.app == "notepad" and obs.host is None
        assert any(n.role in ("edit", "document") and "focused" in n.states for n in obs.nodes)
        assert any(n.role == "window" for n in obs.nodes) and obs.width > 0 and obs.height > 0
    finally:
        proc.kill()


@pytest.fixture
def fake_com(monkeypatch):
    """A comtypes that counts the UI Automation clients it makes; the client cache is empty before and after."""
    made: list[int] = []
    comtypes, client = types.ModuleType("comtypes"), types.ModuleType("comtypes.client")
    gen, ui = types.ModuleType("comtypes.gen"), types.ModuleType("comtypes.gen.UIAutomationClient")
    ui.CUIAutomation = ui.IUIAutomation = object()  # type: ignore[attr-defined]
    client.GetModule = lambda dll: None  # type: ignore[attr-defined]
    client.CreateObject = lambda cls, interface=None: made.append(1) or object()  # type: ignore[attr-defined]
    comtypes.client, comtypes.gen, gen.UIAutomationClient = client, gen, ui  # type: ignore[attr-defined]
    for name, mod in {
        "comtypes": comtypes,
        "comtypes.client": client,
        "comtypes.gen": gen,
        "comtypes.gen.UIAutomationClient": ui,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    uia._client.cache_clear()
    yield made
    uia._client.cache_clear()


def test_automation_created_once(fake_com):
    first = uia._automation()
    assert uia._automation() is first and uia._automation() is first
    assert fake_com == [1]  # one UI Automation client for every read, not one per call


def test_automation_used_only_on_its_creating_thread(fake_com):
    """The client belongs to the screen thread: a call from any other thread is refused, never served."""
    uia._automation()  # this thread creates it
    seen: list[BaseException] = []

    def other():
        try:
            uia._automation()
        except RuntimeError as e:
            seen.append(e)

    t = threading.Thread(target=other)
    t.start()
    t.join(5)
    assert not t.is_alive() and len(seen) == 1 and "screen thread" in str(seen[0])
    assert uia._automation() is not None  # the creating thread still gets it


def N(i, parent, name="n"):
    return Node(
        i=i, parent=parent, role="pane", name=name, value=None, states=[], rect=(0, 0, 1, 1), rid=None, actions=[]
    )


def test_splice_renumbers_the_windows_after_it():
    nodes = [N(0, None, "A"), N(1, 0), N(2, None, "B"), N(3, 2), N(4, 3)]
    new = [N(0, None, "A2"), N(1, 0), N(2, 1), N(3, 0)]  # the first window grew by two nodes
    out, els, roots = uia.splice(nodes, list("abcde"), {0: 10, 2: 20}, 0, new, list("vwxy"))
    assert [(n.i, n.parent, n.name) for n in out] == [
        (0, None, "A2"),
        (1, 0, "n"),
        (2, 1, "n"),
        (3, 0, "n"),
        (4, None, "B"),
        (5, 4, "n"),
        (6, 5, "n"),
    ]
    assert els == list("vwxy") + list("cde") and roots == {0: 10, 4: 20}
    last = uia.splice(out, els, roots, 4, [N(4, None, "B2")], ["z"])  # the last window shrank to one node
    assert [n.i for n in last[0]] == [0, 1, 2, 3, 4] and last[0][4].name == "B2"
    assert last[1] == list("vwxy") + ["z"] and last[2] == {0: 10, 4: 20}


def _obs(nodes):
    return Observation(app="x", host=None, nodes=nodes, screenshot=False, width=10, height=10, seq=0)


def test_read_window_reads_only_the_one_window(monkeypatch):
    calls = []
    monkeypatch.setattr(uia, "_top_windows", lambda: [10, 20])
    monkeypatch.setattr(uia, "_automation", lambda: (SimpleNamespace(TreeScope_Subtree=7), object()))
    monkeypatch.setattr(uia, "_request", lambda *a: object())

    def window_nodes(auto, req, hwnd, start, elements):
        calls.append((hwnd, start))
        elements.append(f"live{hwnd}")
        return [N(start, None, "B2"), N(start + 1, start), N(start + 2, start)]

    monkeypatch.setattr(uia, "window_nodes", window_nodes)
    last = _obs([N(0, None, "A"), N(1, 0), N(2, None, "B"), N(3, 2)])
    els, roots = ["a0", "a1", "b0", "b1"], {0: 10, 2: 20}
    obs = uia.read_window(last, els, roots, 2)
    assert calls == [(20, 2)] and obs is not None
    assert [n.name for n in obs.nodes] == ["A", "n", "B2", "n", "n"] and obs.app == "x"
    assert els == ["a0", "a1", "live20"] and roots == {0: 10, 2: 20}  # `elements` and `roots` kept in step


def test_read_window_gives_none_when_the_window_cannot_be_reread(monkeypatch):
    monkeypatch.setattr(uia, "_top_windows", lambda: [10])
    monkeypatch.setattr(uia, "_automation", lambda: (SimpleNamespace(TreeScope_Subtree=7), object()))
    monkeypatch.setattr(uia, "_request", lambda *a: object())
    monkeypatch.setattr(uia, "window_nodes", lambda *a: None)  # closed since it was listed
    last, els, roots = _obs([N(0, None, "A"), N(1, None, "B")]), ["a", "b"], {0: 10, 1: 20}
    assert uia.read_window(last, els, roots, 1) is None  # 20 is not a window the full read would list now
    assert uia.read_window(last, els, roots, 0) is None  # listed, but unreadable
    assert uia.read_window(last, els, roots, 5) is None  # not a root
    assert els == ["a", "b"] and roots == {0: 10, 1: 20}  # nothing changed


def test_bound_screen_thread_wins_over_a_first_call_elsewhere(fake_com):
    uia.bind_screen_thread()  # this thread plays the screen thread
    seen: list[BaseException] = []

    def other():
        try:
            uia._automation()  # a wrong thread, and the first call: it must fail, not take the client
        except RuntimeError as e:
            seen.append(e)

    t = threading.Thread(target=other)
    t.start()
    t.join(5)
    assert len(seen) == 1 and fake_com == []
    assert uia._automation() is not None and fake_com == [1]
