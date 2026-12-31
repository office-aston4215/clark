import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import get_args

import pytest

from clark.protocol.contracts import Action, Expect, Node, Observation, Typed
from clark.protocol.tree import locator
from clark.screen import act
from clark.screen import desktop as wd
from clark.screen.act import blocked, normalized, replay_step, run_batch

SECRET = "hunter2-secret"


def node(i, role="button", name="", rid=None, parent=None):
    return Node(
        i=i, parent=parent, role=role, name=name, value=None, states=[], rect=(0, 0, 10, 10), rid=rid, actions=["click"]
    )


def obs(nodes, app="notepad", host=None):
    return Observation(app=app, host=host, nodes=nodes, screenshot=False, width=100, height=100, seq=0)


class FakeDesktop:
    def __init__(self, nodes, app="notepad", host=None):
        self.nodes, self.cur_app, self.host = nodes, app, host
        self.reads, self.performed, self.settled = 0, [], []
        self.window_reads: list[int] = []  # the root index of each `read_window`
        self.own = False
        self.app_nodes: set[int] | None = None  # the node indices in the foreground window; None: all of them

    def in_app(self, i):
        return self.app_nodes is None or i in self.app_nodes

    def read(self):
        self.reads += 1
        return obs(self.nodes, self.cur_app, self.host)

    def read_window(self, root):
        self.window_reads.append(root)
        return obs(self.nodes, self.cur_app, self.host)

    def perform(self, n, action):
        self.performed.append((n.i if n else None, action.op, action.typed.value if action.typed else action.text))

    def address(self):
        return self.host

    def app(self):
        return self.cur_app

    def settle(self, final):
        self.settled.append(final)

    def own_foreground(self):
        return self.own


NODES = [node(0, "window", "Notes"), node(1, "button", "Save", parent=0), node(2, "button", "Open", parent=0)]
PW = Node(
    i=3,
    parent=0,
    role="edit",
    name="Password",
    value=None,
    states=["password", "focused"],
    rect=(0, 0, 10, 10),
    rid=None,
    actions=["set_text"],
)
PLAIN = PW.model_copy(update={"i": 4, "name": "User", "states": ["focused"]})
FIELDS = [*NODES, PW]


def click(target, role="button", name=""):
    return Action(op="click", target=target, expect=Expect(role=role, name=name))


def test_batch_stops_at_first_mismatch():
    d = FakeDesktop(NODES)
    res = run_batch(d, 5, [click(1, name="Save"), click(2, name="Delete"), click(1, name="Save")], obs(NODES))
    assert (res.seq, res.done, res.stop) == (5, 1, "mismatch")
    assert d.performed == [(1, "click", None)]


def test_batch_observes_once():
    d = FakeDesktop(NODES)
    res = run_batch(d, 1, [Action(op="key", keys="ctrl+s"), Action(op="wait", ms=0)], obs(NODES))
    assert (res.done, res.stop) == (2, None)
    assert d.reads == 1 and res.observation.app == "notepad"


TWO = [*NODES, node(3, "window", "Other"), node(4, "button", "Go", parent=3), node(5, "button", "Stop", parent=3)]


def test_batch_rereads_only_target_window():
    d = FakeDesktop(TWO)
    res = run_batch(d, 1, [click(4, name="Go")], obs(TWO))
    assert res.done == 1 and d.window_reads == [3]  # the root of the target's window, not window 0
    assert d.reads == 1  # the final observation; no full read before the action


def test_batch_rereads_each_window_once_and_again_after_an_action():
    class Renames(FakeDesktop):
        def perform(self, n, action):
            super().perform(n, action)
            if n and n.name == "Go":
                self.nodes = [*TWO[:5], node(5, "button", "Halt", parent=3)]  # the click changed the screen

    d = Renames(TWO)
    res = run_batch(d, 1, [click(4, name="Go"), click(5, name="Stop"), click(1, name="Save")], obs(TWO))
    assert (res.done, res.stop) == (1, "mismatch") and d.window_reads == [3, 3]  # re-read after the click: not stale


def test_full_read_inside_the_batch_makes_the_next_target_read_in_full():
    """A type without a target reads the whole screen for the focused field; that read renumbers the desktop, so the
    root index of the older working observation must not be used for the next targeted action."""

    class Grows(FakeDesktop):
        def read(self):
            if self.reads == 0:  # the focus read: window 0 has since gained a node, so every later index moved
                shift = {"i": lambda n: n.i + 1, "parent": lambda n: None if n.parent is None else n.parent + 1}
                moved = [n.model_copy(update={k: f(n) for k, f in shift.items()}) for n in TWO]
                self.nodes = [PW.model_copy(update={"i": 0, "parent": None}), *moved]
            return super().read()

        def read_window(self, root):
            self.window_reads.append(root)
            raise AssertionError("a root index from before the full read must not be used")

    d = Grows(TWO)
    pw = Action(op="type", typed=Typed(value=SECRET, apps=["notepad"], sites=[], part="password"))
    res = run_batch(d, 1, [pw, click(4, name="Go")], obs(TWO))
    assert d.window_reads == [] and (res.done, res.stop) == (2, None)
    assert d.performed[-1] == (5, "click", None)  # Go, one further than in the last observation


def test_no_reread_without_change():
    d = FakeDesktop(TWO)
    look = Action(op="look", target=4, expect=Expect(role="button", name="Go"))
    again = Action(op="look", target=5, expect=Expect(role="button", name="Stop"))
    res = run_batch(d, 1, [look, again], obs(TWO))
    assert res.done == 2 and d.window_reads == [3]  # a look changes nothing: the window is read once
    d = FakeDesktop(TWO)
    res = run_batch(d, 1, [look, click(1, name="Save")], obs(TWO))
    assert d.window_reads == [3, 0]  # another window is read on its own first use


def test_gone_window_falls_back_to_a_full_read():
    class Closed(FakeDesktop):
        def read_window(self, root):
            self.window_reads.append(root)
            return self.read()  # what WindowsDesktop does when the window cannot be re-read

    d = Closed(NODES)
    res = run_batch(d, 1, [click(4, name="Go")], obs(TWO))
    assert (res.done, res.stop) == (0, "not_found") and d.reads == 2


def test_windows_desktop_read_window_keeps_its_state_in_step(monkeypatch):

    d = object.__new__(wd.WindowsDesktop)
    d._els, d._roots, d._nodes, d._last = ["live"], {0: 42}, NODES, obs(NODES)
    spliced, full = obs(TWO), obs([NODES[0]])
    monkeypatch.setattr(wd.uia, "read_window", lambda last, els, roots, root: spliced if root == 0 else None)
    monkeypatch.setattr(wd.uia, "read", lambda elements, roots: full)
    assert d.read_window(0) is spliced and d._nodes == TWO and d._last is spliced
    assert d.read_window(7) is full and d._nodes == full.nodes  # not re-readable: a full read, as before


def test_a_target_the_observation_never_had_is_not_found():
    d = FakeDesktop(NODES)
    typed = Action(op="type", target=99, typed=Typed(value=SECRET, apps=["notepad"], sites=[], part="password"))
    res = run_batch(d, 1, [typed], obs(NODES))
    assert (res.done, res.stop) == (0, "not_found") and "99" in res.detail and d.performed == []


def test_batch_not_found():
    nodes = [*NODES, node(3, "edit", "Query", parent=0)]
    d = FakeDesktop(NODES)
    res = run_batch(d, 1, [click(3, "edit", "Query")], obs(nodes))
    assert (res.done, res.stop) == (0, "not_found") and d.performed == []


def typed(apps=(), sites=(), part="password", **kw):
    return Action(op="type", typed=Typed(value=SECRET, apps=list(apps), sites=list(sites), part=part), **kw)


def test_typed_refused_on_wrong_site_types_nothing():
    for host, want in (("evil.example", "wrong_site"), (None, "site_unknown")):
        d = FakeDesktop(FIELDS, app="chrome.exe", host=host)
        res = run_batch(d, 1, [typed(sites=["good.example"])], obs(FIELDS, "chrome.exe", host))
        assert (res.done, res.stop) == (0, want) and d.performed == []


def test_typed_allowed_on_site():
    d = FakeDesktop(FIELDS, app="chrome.exe", host="a.good.example")
    res = run_batch(d, 1, [typed(sites=["good.example"])], obs(FIELDS, "chrome.exe", "a.good.example"))
    assert (res.done, res.stop) == (1, None) and d.performed == [(None, "type", SECRET)]


def test_typed_value_never_in_result():
    class Boom(FakeDesktop):
        def perform(self, n, action):
            raise RuntimeError(f"failed typing {action.typed.value}")

    cases = [
        (FakeDesktop(FIELDS, "chrome.exe", "evil.example"), typed(sites=["good.example"])),
        (FakeDesktop(FIELDS, "notepad"), typed(apps=["notepad"])),
        (Boom(FIELDS, "notepad"), typed(apps=["notepad"])),
    ]
    for d, a in cases:
        res = run_batch(d, 1, [a], obs(FIELDS))
        assert SECRET not in res.model_dump_json() and SECRET not in repr(res)
    assert res.stop == "failed"


def test_password_into_plain_field_refused():
    d = FakeDesktop([*NODES, PLAIN], "notepad")
    res = run_batch(d, 1, [typed(apps=["notepad"])], obs(NODES))  # no target: the focused node decides
    assert (res.done, res.stop) == (0, "wrong_field") and "only into a password field" in res.detail
    assert d.performed == [] and SECRET not in res.model_dump_json()
    d = FakeDesktop([*NODES, PLAIN], "notepad")  # with a target: the target decides
    a = typed(apps=["notepad"], target=4, expect=Expect(role="edit", name="User"))
    assert run_batch(d, 1, [a], obs([*NODES, PLAIN])).stop == "wrong_field" and d.performed == []


def test_user_into_password_field_refused():
    for part in ("user", "totp"):
        d = FakeDesktop(FIELDS, "notepad")
        res = run_batch(d, 1, [typed(apps=["notepad"], part=part)], obs(FIELDS))
        assert (res.done, res.stop) == (0, "wrong_field") and f"a {part} never goes into a password field" in res.detail
        assert d.performed == []
    d = FakeDesktop([*NODES, PLAIN], "notepad")  # a user name into a plain field is fine
    assert run_batch(d, 1, [typed(apps=["notepad"], part="user")], obs(NODES)).done == 1


def test_type_without_target_checks_focused():
    d = FakeDesktop(NODES, "notepad")  # nothing focused: a password has nowhere known to go
    assert run_batch(d, 1, [typed(apps=["notepad"])], obs(NODES)).stop == "wrong_field"
    assert run_batch(d, 1, [typed(apps=["notepad"], part="user")], obs(NODES)).done == 1
    d = FakeDesktop(FIELDS, "notepad")
    assert run_batch(d, 1, [typed(apps=["notepad"])], obs(FIELDS)).done == 1


def test_focus_moves_to_plain_field_mid_type(monkeypatch):
    """The live focused element is checked before every character: once focus left the password field, no more keys."""
    from clark.screen.act import FieldRefused
    from clark.screen.desktop import WindowsDesktop

    desktop = object.__new__(WindowsDesktop)
    states = iter([(True, True), (True, True), (False, True), (False, True)])  # (is password, is the target)
    monkeypatch.setattr(desktop, "_focus_state", lambda node: next(states))
    sent = []
    monkeypatch.setattr(wd, "_send", lambda *events: sent.append(events))
    with pytest.raises(FieldRefused) as e:
        wd._type("abcd", desktop._field_guard(PW, "password"))
    assert len(sent) == 2 and e.value.part == "password" and SECRET not in str(e.value)
    # a focus that is not the target is refused as well, and a user name never goes into a password field
    monkeypatch.setattr(desktop, "_focus_state", lambda node: (True, False))
    with pytest.raises(FieldRefused):
        desktop._field_guard(PW, "password")()
    monkeypatch.setattr(desktop, "_focus_state", lambda node: (True, True))
    with pytest.raises(FieldRefused):
        desktop._field_guard(None, "user")()


def test_field_refused_in_perform_is_wrong_field():
    from clark.screen.act import FieldRefused

    class Moved(FakeDesktop):
        def perform(self, n, action):
            raise FieldRefused(action.typed.part)

    res = run_batch(Moved(FIELDS, "notepad"), 1, [typed(apps=["notepad"])], obs(FIELDS))
    assert (res.done, res.stop) == (0, "wrong_field") and "only into a password field" in res.detail


PIN = "2580"
KEYS = [
    Node(
        i=10 + d,
        parent=0,
        role="button",
        name=str(d),
        value=None,
        states=[],
        rect=(d, 0, d + 1, 1),
        rid=f"key{d}",
        actions=["click"],
    )
    for d in range(10)
]
PAD = [*NODES, *KEYS]


def keypad(value=PIN, apps=("notepad",), sites=(), part="password"):
    return Action(op="keypad", typed=Typed(value=value, apps=list(apps), sites=list(sites), part=part))


@pytest.fixture
def quick(monkeypatch):
    """The pause after each key, away: the rule under test is which key is pressed, not how long it waits."""
    monkeypatch.setattr(act.time, "sleep", lambda seconds: None)


def test_keypad_presses_one_key_per_digit(quick):
    d = FakeDesktop(PAD, "notepad")
    res = run_batch(d, 1, [keypad()], obs(PAD))
    assert (res.done, res.stop) == (1, None)
    assert d.performed == [(12, "click", None), (15, "click", None), (18, "click", None), (10, "click", None)]
    assert PIN not in res.model_dump_json()  # the value is in no result: only plain clicks reached the desktop


def test_keypad_finds_each_key_on_a_fresh_read(quick):
    """A scrambled pad is laid out anew for every press: the next digit's key is the one named for it *now*."""

    class Scrambles(FakeDesktop):
        def perform(self, n, action):
            super().perform(n, action)
            self.nodes = [
                *NODES,
                *(k.model_copy(update={"name": str((int(k.rid[3:]) + len(self.performed)) % 10)}) for k in KEYS),
            ]

    d = Scrambles(PAD, "notepad")
    assert run_batch(d, 1, [keypad()], obs(PAD)).done == 1
    assert [i for i, _, _ in d.performed] == [12, 14, 16, 17]  # key i holds digit (i - 10 + presses) % 10


def test_keypad_refused_without_a_whole_number_keypad(quick):
    """Nine keys, two keys for one digit, or none at all: the pad is never guessed at, and the reason names no digit."""
    for nodes in ([n for n in PAD if n.rid != "key7"], [*PAD, node(20, "button", "5", rid="key5b", parent=0)], NODES):
        d = FakeDesktop(nodes, "notepad")
        res = run_batch(d, 1, [keypad()], obs(nodes))
        assert (res.done, res.stop, res.detail) == (0, "failed", act.NO_KEYPAD)
        assert d.performed == [] and not any(c in res.detail for c in "0123456789")


def test_keypad_refuses_a_value_that_is_not_all_digits(quick):
    for value in ("25 80", "pw-1", ""):
        d = FakeDesktop(PAD, "notepad")
        res = run_batch(d, 1, [keypad(value)], obs(PAD))
        assert (res.done, res.stop, res.detail) == (0, "failed", act.KEYPAD_DIGITS)
        assert d.performed == []


def test_keypad_refused_outside_the_credentials_app(quick):
    d = FakeDesktop(PAD, "chrome.exe", "evil.example")
    res = run_batch(d, 1, [keypad(sites=["good.example"])], obs(PAD, "chrome.exe", "evil.example"))
    assert (res.done, res.stop) == (0, "wrong_site") and d.performed == []


def test_keypad_stops_when_another_app_comes_to_the_front(quick):
    """The rest of the PIN never lands in the app that took the foreground mid-entry."""

    class Switches(FakeDesktop):
        def perform(self, n, action):
            super().perform(n, action)
            self.cur_app = "chrome.exe"

    d = Switches(PAD, "notepad")
    res = run_batch(d, 1, [keypad()], obs(PAD))
    assert (res.done, res.stop, res.detail) == (0, "failed", act.KEYPAD_MOVED)
    assert len(d.performed) == 1  # the first key, and nothing after it


def test_keypad_refused_while_a_field_that_shows_its_text_has_the_focus(quick):
    shown = [*PAD, PLAIN]
    d = FakeDesktop(shown, "notepad")
    res = run_batch(d, 1, [keypad()], obs(shown))
    assert (res.done, res.stop) == (0, "wrong_field") and "only into a password field" in res.detail
    assert d.performed == []
    hidden = [*PAD, PW]  # a focused password field is where a PIN belongs
    assert run_batch(FakeDesktop(hidden, "notepad"), 1, [keypad()], obs(hidden)).done == 1


def test_keypad_without_a_credential_is_refused(quick):
    d = FakeDesktop(PAD, "notepad")
    res = run_batch(d, 1, [Action(op="keypad")], obs(PAD))
    assert (res.done, res.stop, res.detail) == (0, "failed", act.KEYPAD_NEEDS_CREDENTIAL) and d.performed == []


def test_keypad_reasons_are_the_same_on_both_platforms():
    """The shared batch cases compare only `stop`; these reasons are what the owner and the Agent read, so the Kotlin
    copies must say the same words and hold no digit."""
    import re

    kt = (
        Path(__file__).parents[4] / "clients/android/app/src/main/java/com/aston4215/clark/control/Actions.kt"
    ).read_text(encoding="utf-8")
    for name in ("NO_KEYPAD", "KEYPAD_DIGITS", "KEYPAD_MOVED", "KEYPAD_NEEDS_CREDENTIAL"):
        text = getattr(act, name)
        assert re.search(rf'const val {name} = "{re.escape(text)}"', kt), name
        assert not any(c in text for c in act.DIGITS), name
    assert re.search(rf"const val KEYPAD_DIGIT_MS = {act.KEYPAD_DIGIT_MS}L", kt)


def test_replay_finds_one():
    assert replay_step(NODES, {"op": "click", "locator": asdict(locator(NODES, 2))}) == 2


def test_replay_ambiguous_hands_over():
    twin = [*NODES, node(3, "button", "Save", parent=0)]
    s = {"op": "click", "locator": {"role": "button", "name": "Save", "rid": None, "path": ["window", "button"]}}
    assert replay_step(twin, s) == "handover"


def test_replay_missing_hands_over():
    s = {"op": "click", "locator": {"role": "button", "name": "Gone", "rid": None, "path": ["window", "pane", "x"]}}
    assert replay_step(NODES, s) == "handover"


def test_batch_ambiguous_target_stops():
    twin = [*NODES, node(3, "button", "Save", parent=0)]
    d = FakeDesktop(twin)
    gone = obs([*NODES[:2], node(7, "button", "Save", parent=0)])  # index 7 is not in the fresh read
    res = run_batch(d, 1, [click(7, name="Save")], gone)
    assert (res.done, res.stop) == (0, "not_found") and "ambiguous" in res.detail and d.performed == []


def test_open_app_accepts_only_bare_names():
    bad_names = [
        "C:\\x\\evil.exe",
        "\\\\host\\share\\a.exe",
        "https://evil.example",
        "..\\a",
        "a/b",
        "shell:Startup",
        None,
    ]
    for bad in bad_names:
        d = FakeDesktop(NODES)
        res = run_batch(d, 1, [Action(op="open_app", app=bad)], obs(NODES))
        assert (res.done, res.stop, res.detail) == (0, "failed", "app name refused") and d.performed == []
    for ok in (
        "notepad",
        "calc.exe",
        "Google Chrome",
        "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    ):
        d = FakeDesktop(NODES)
        assert run_batch(d, 1, [Action(op="open_app", app=ok)], obs(NODES)).done == 1


def test_result_scrubs_typed_value_echoed_by_a_field():
    class Echo(FakeDesktop):
        def perform(self, n, action):
            super().perform(n, action)
            self.nodes = [m.model_copy(update={"value": f"user {SECRET}!"}) if m.i == 2 else m for m in self.nodes]

    d = Echo(NODES, "notepad")
    a = Action(
        op="set_text",
        target=2,
        expect=Expect(role="button", name="Open"),
        typed=Typed(value=SECRET, apps=["notepad"], sites=[], part="user"),
    )
    res = run_batch(d, 1, [a], obs(NODES))
    assert res.done == 1 and SECRET not in res.model_dump_json()
    assert res.observation.nodes[2].value is None


def test_result_scrubs_typed_value_shown_as_a_name():
    """A PIN screen shows what it took in a plain element, whose text Android reports as the name and never as a
    value: a `value`-only scrub would hand the model the digits it must not see."""

    class Shows(FakeDesktop):
        def perform(self, n, action):
            super().perform(n, action)
            self.nodes = [*PAD, node(30, "text", PIN, parent=0)]  # the pad stays; the row above it shows the digits

    d = Shows(PAD, "notepad")
    res = run_batch(d, 1, [keypad()], obs(PAD))
    assert res.done == 1 and PIN not in res.model_dump_json()
    assert [n.name for n in res.observation.nodes if n.i == 30] == [""]


def test_keypad_never_presses_a_key_another_window_draws(quick):
    """An app with an overlay permission can draw a whole pad over the credential's app: the keys are taken from the
    foreground window only, as `_check_typed` requires of a typed target."""
    d = FakeDesktop(PAD, "notepad")
    d.app_nodes = {n.i for n in NODES}  # the keys belong to another window
    res = run_batch(d, 1, [keypad()], obs(PAD))
    assert (res.done, res.stop, res.detail) == (0, "failed", act.NO_KEYPAD) and d.performed == []


def test_unknown_op_fails():
    """An op Windows does not implement is a clear error (so the batch stops `failed`), never a silent `done`."""
    from clark.screen.desktop import WindowsDesktop

    desktop = object.__new__(WindowsDesktop)
    with pytest.raises(ValueError, match="bogus is not supported on Windows yet"):
        desktop.perform(None, Action.model_construct(op="bogus"))


def test_untargeted_keys_go_only_to_the_window_the_screen_was_read_in(monkeypatch):
    """2026-12-25 09:05 and 2026-12-27 00:50: a Save As dialog closed between the read and the action, so the path
    and its Enter went into the terminal session behind it and were sent there as a message. Keys and text of an
    action without a target reach only the window that held the keyboard focus when the screen was read."""
    u = FakeUser32(fg=42)
    d = _desktop(monkeypatch, u)
    d._fg_read = 42  # the Save As dialog was the foreground window when the screen was read
    sent = []
    monkeypatch.setattr(wd, "_send", lambda *events: sent.append(events))
    d.perform(None, Action(op="type", text="D:\\research"))  # the dialog still holds the keyboard
    assert sent
    before = len(sent)
    u.fg = 7  # the dialog closed: the window behind it has the keyboard now
    # a named target takes no keys: the foreground does
    actions = [
        Action(op="type", text="D:\\research"),
        Action(op="key", keys="enter"),
        Action(op="back"),
        Action(op="key", target=1, keys="enter"),
    ]
    for action in actions:
        with pytest.raises(wd.WindowRefused, match="another window than the one the screen was read in"):
            d.perform(d._nodes[1] if action.target is not None else None, action)
    assert len(sent) == before  # nothing reached the window behind


def test_targeted_type_needs_the_target_in_front(monkeypatch):
    """Focusing an element of a background window can fail quietly, and the text would then go to the window in
    front of it. Plain text is held to the window the credential path is already held to."""
    u = FakeUser32(fg=7)  # the target's window is 42, another one is in front
    d = _desktop(monkeypatch, u)
    monkeypatch.setattr(wd, "_send", lambda *events: None)
    monkeypatch.setattr(wd, "_click_at", lambda *a, **k: None)
    monkeypatch.setattr(d, "_focus", lambda n: None)  # SetFocus did not bring the window forward
    with pytest.raises(wd.WindowRefused, match="another window than the target's"):
        d.perform(d._nodes[1], Action(op="type", target=1, text="hello"))
    u.fg = 42
    d.perform(d._nodes[1], Action(op="type", target=1, text="hello"))  # in front: it runs


def test_untargeted_keys_run_when_nothing_was_read(monkeypatch):
    """No read yet says nothing about the keyboard: the action runs, as it did before."""
    d = _desktop(monkeypatch, FakeUser32(fg=7))  # `_fg_read` is the class default, None
    sent = []
    monkeypatch.setattr(wd, "_send", lambda *events: sent.append(events))
    d.perform(None, Action(op="key", keys="enter"))
    assert sent


def test_a_read_records_the_foreground_window(monkeypatch):
    """The baseline comes from the read itself, so a window with nothing read as focused is covered too."""
    d = _desktop(monkeypatch, FakeUser32(fg=42))
    spliced = obs([node(0, "window", "Save As")])
    monkeypatch.setattr(wd.uia, "read", lambda elements, roots: obs(NODES))
    monkeypatch.setattr(wd.uia, "read_window", lambda last, els, roots, root: spliced)
    d._last = None
    d.read()
    assert d._fg_read == 42
    monkeypatch.setattr(wd.win32, "user32", lambda: FakeUser32(fg=7))
    d.read_window(0)
    assert d._fg_read == 7  # a re-read moves the baseline to where the keyboard is now


def test_no_settle_after_look_or_wait():
    d = FakeDesktop(NODES)
    actions = [Action(op="look"), Action(op="wait", ms=0), Action(op="wait_text", text="save", seconds=1)]
    res = run_batch(d, 1, actions, obs(NODES))
    assert (res.done, res.stop, d.settled) == (3, None, [])


def test_run_batch_settles_each_and_final():
    d = FakeDesktop(NODES)
    run_batch(d, 1, [click(1, name="Save"), Action(op="wait", ms=0), Action(op="key", keys="ctrl+s")], obs(NODES))
    assert d.settled == [False, False, True]  # the click, the key, then the final one before the observation


def test_changes_screen_lists_every_changing_op():
    from clark.screen.act import CHANGES_SCREEN

    ops = set(get_args(Action.model_fields["op"].annotation))
    assert ops - {"look", "wait", "wait_text"} == CHANGES_SCREEN


def _key_batch(keys, own=False):
    d = FakeDesktop(NODES)
    d.own = own
    res = run_batch(d, 1, [Action(op="key", keys=keys)], obs(NODES))
    return d, res


def test_win_l_allowed():  # owner decision: only the Copilot key is refused
    for keys in ("win+l", "Windows+L", "l+win"):
        _d, res = _key_batch(keys)
        assert (res.done, res.stop) == (1, None)
        assert not blocked(keys, False)


def test_ctrl_alt_del_and_ctrl_shift_esc_allowed():  # owner decision: only the Copilot key is refused
    for keys in ("ctrl+alt+delete", "alt+del+ctrl", "delete+ctrl+alt", "ctrl+shift+esc", "escape+shift+ctrl"):
        _d, res = _key_batch(keys)
        assert (res.done, res.stop) == (1, None)
    assert normalized("Ctrl+Alt+Del") == frozenset({"ctrl", "alt", "delete"})


def test_control_character_keys_blocked():
    """VkKeyScanW maps the ESC character to VK_ESCAPE: such a part is refused by `_unsendable` whatever chord it
    builds."""
    from clark.screen.desktop import _press

    for keys in ("ctrl+shift+\u001b", "\t", "ctrl+\x7f", "ctrl+ "):
        d, res = _key_batch(keys)
        assert (res.done, res.stop) == (0, "blocked") and d.performed == []
        with pytest.raises(ValueError, match="not a printable key"):
            _press(keys)


def test_copilot_f23_blocked():
    d, res = _key_batch("win+shift+f23")
    assert res.stop == "blocked" and d.performed == []
    assert blocked("f23", False) and not blocked("f22", False)


def test_alt_f4_blocked_only_on_own_window():
    d, res = _key_batch("alt+f4", own=True)
    assert res.stop == "blocked" and d.performed == []
    d, res = _key_batch("alt+f4", own=False)
    assert (res.done, res.stop) == (1, None)


def test_ctrl_s_allowed():  # passes before the change (guard)
    _d, res = _key_batch("ctrl+s", own=True)
    assert (res.done, res.stop) == (1, None)
    assert not blocked("ctrl+shift+t", True) and not blocked("alt+left", True)


# --- window actions, open_link, wait_text, long_press ------------------------------------------------------------


class FakeUser32:
    """The window functions of user32 with state; `refuse` names the calls that answer FALSE."""

    def __init__(self, refuse=(), fg=7):
        self.refuse, self.fg, self.calls = set(refuse), fg, []
        self.iconic = self.zoomed = False

    def GetForegroundWindow(self):
        return self.fg

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("focus", hwnd))
        if "SetForegroundWindow" in self.refuse:
            return 0
        if "keep_fg" not in self.refuse:  # TRUE answer, foreground unchanged: the foreground lock
            self.fg = hwnd
        return 1

    def ShowWindow(self, hwnd, cmd):
        self.calls.append(("show", hwnd, cmd))
        if "show" not in self.refuse:
            self.iconic, self.zoomed = cmd == 6, cmd == 3
        return 1

    def VkKeyScanW(self, code):
        return code

    def IsIconic(self, hwnd):
        return int(self.iconic)

    def IsZoomed(self, hwnd):
        return int(self.zoomed)

    def PostMessageW(self, hwnd, msg, w, lp):
        self.calls.append(("post", hwnd, msg))
        return 0 if "PostMessageW" in self.refuse else 1

    def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags):
        self.calls.append(("pos", hwnd, x, y, cx, cy, flags))
        return 0 if "SetWindowPos" in self.refuse else 1


class Via(FakeDesktop):
    """A fake screen whose `perform` is the real WindowsDesktop one."""

    def __init__(self, real):
        super().__init__(getattr(real, "_nodes", NODES))
        self.real = real

    def perform(self, n, action):
        self.real.perform(n, action)


def _desktop(monkeypatch, u32):

    monkeypatch.setattr(wd.win32, "user32", lambda: u32)
    monkeypatch.setattr(wd.win32, "window_pid", lambda hwnd: 4321 if hwnd != 99 else os.getpid())
    d = object.__new__(wd.WindowsDesktop)
    d._nodes = [node(0, "window", "Notes"), node(1, "button", "Save", parent=0)]
    d._roots = {0: 42}
    d._els = []
    return d


def test_window_ops_call_user32(monkeypatch):
    u = FakeUser32()
    d = _desktop(monkeypatch, u)
    target = d._nodes[1]  # a button: its window is the root's, 42
    d.perform(target, Action(op="focus"))
    assert u.fg == 42
    d.perform(target, Action(op="minimize"))
    assert u.iconic
    d.perform(target, Action(op="maximize"))
    assert u.zoomed and not u.iconic
    d.perform(target, Action(op="restore"))
    assert not u.zoomed and not u.iconic
    d.perform(target, Action(op="move", x=10, y=20))
    d.perform(target, Action(op="resize", width=300, height=200))
    d.perform(None, Action(op="close"))  # no target: the foreground window
    assert [c for c in u.calls if c[0] in ("post", "pos")] == [
        ("pos", 42, 10, 20, 0, 0, 0x1 | 0x4),
        ("pos", 42, 0, 0, 300, 200, 0x2 | 0x4),
        ("post", 42, 0x10),
    ]
    assert [c for c in u.calls if c[0] == "show"] == [("show", 42, 6), ("show", 42, 3), ("show", 42, 9)]


def test_window_op_refusal_stops_failed(monkeypatch):
    cases = {
        "focus": "SetForegroundWindow",
        "close": "PostMessageW",
        "move": "SetWindowPos",
        "maximize": "show",
        "focus ": "keep_fg",
    }
    for key, refuse in cases.items():
        op = key.strip()
        d = _desktop(monkeypatch, FakeUser32(refuse={refuse}))
        res = run_batch(Via(d), 1, [Action(op=op, target=1, x=1, y=2)], obs(d._nodes))
        assert (res.done, res.stop, res.detail) == (0, "failed", f"{op} was refused by Windows"), key


def test_window_op_missing_params_fail(monkeypatch):
    d = _desktop(monkeypatch, FakeUser32())
    res = run_batch(Via(d), 1, [Action(op="resize", width=5)], obs(d._nodes))
    assert res.stop == "failed" and res.done == 0


def test_open_link_refuses_file_scheme(monkeypatch):

    opened = []
    monkeypatch.setattr(wd.os, "startfile", opened.append, raising=False)
    d = object.__new__(wd.WindowsDesktop)
    for url in (
        "file:///C:/Windows/notepad.exe",
        "javascript:alert(1)",
        "ms-settings:",
        "C:\\x.exe",
        "http://",
        "",
        "https:example.com",
        " https://a.com",
        "\thttps://a.com",
        "https://a.com\n",
        "https://a\x00.com",
        "https://a.com/\u2003x",
        "https://a.com/\u200bx",
    ):
        with pytest.raises(ValueError, match="open_link takes http and https"):
            d.perform(None, Action(op="open_link", url=url))
    assert opened == []
    d.perform(None, Action(op="open_link", url="https://example.com/a?b=1"))
    d.perform(None, Action(op="open_link", url="HTTP://example.com"))
    assert opened == ["https://example.com/a?b=1", "HTTP://example.com"]
    res = run_batch(Via(d), 1, [Action(op="open_link", url="file:///x")], obs(NODES))
    assert (res.done, res.stop) == (0, "failed")


class Appearing(FakeDesktop):
    """The text shows up on the `after`th read."""

    def __init__(self, after):
        super().__init__(list(NODES))
        self.after = after

    def read(self):
        o = super().read()
        if self.reads >= self.after:
            self.nodes = [*NODES, node(9, "text", "Done loading")]
        return o


def test_wait_text_found(monkeypatch):
    from clark.screen import act

    monkeypatch.setattr(act, "WAIT_TEXT_POLL_MS", 1)
    d = Appearing(after=3)
    res = run_batch(d, 1, [Action(op="wait_text", text="done loading", seconds=5)], obs(NODES))
    assert (res.done, res.stop) == (1, None) and d.performed == []
    assert d.settled == []  # a wait does not change the screen


def test_wait_text_matches_value(monkeypatch):
    from clark.screen import act

    monkeypatch.setattr(act, "WAIT_TEXT_POLL_MS", 1)
    d = FakeDesktop([NODES[0], NODES[1].model_copy(update={"value": "Progress 100%"})])
    res = run_batch(d, 1, [Action(op="wait_text", text="100%", seconds=1)], obs(NODES))
    assert res.done == 1 and res.stop is None


def test_wait_text_not_found_after_seconds(monkeypatch):
    from clark.screen import act

    monkeypatch.setattr(act, "WAIT_TEXT_POLL_MS", 10)
    d = FakeDesktop(NODES)
    res = run_batch(d, 1, [Action(op="wait_text", text="never", seconds=0.1), click(1, name="Save")], obs(NODES))
    assert (res.done, res.stop, res.detail) == (0, "not_found", "text did not appear within 0.1 s")
    assert d.performed == [] and d.reads >= 3


def test_wait_text_without_text_fails():
    res = run_batch(FakeDesktop(NODES), 1, [Action(op="wait_text", seconds=1)], obs(NODES))
    assert (res.done, res.stop) == (0, "failed")


def test_long_press_holds_ms(monkeypatch):
    log = []
    monkeypatch.setattr(wd, "_abs", lambda x, y: (x, y))
    monkeypatch.setattr(wd, "_send", lambda *e: log.append(("send", [i.mi.dwFlags for i in e])))
    monkeypatch.setattr(wd.time, "sleep", lambda s: log.append(("sleep", s)))
    d = object.__new__(wd.WindowsDesktop)
    d._nodes, d._roots, d._els = [], {}, []
    d.perform(None, Action(op="long_press", x=5, y=6, ms=1200))
    d.perform(None, Action(op="long_press", x=5, y=6))
    mv = wd.MOVE | wd.ABSOLUTE | wd.VIRTUALDESK
    assert log == [
        ("send", [mv]),
        ("send", [wd.LDOWN]),
        ("sleep", 1.2),
        ("send", [wd.LUP]),
        ("send", [mv]),
        ("send", [wd.LDOWN]),
        ("sleep", 0.8),
        ("send", [wd.LUP]),
    ]


@pytest.mark.parametrize(
    ("direction", "flag", "delta"),
    [
        (None, wd.WHEEL, -120),
        ("down", wd.WHEEL, -120),
        ("up", wd.WHEEL, 120),
        ("left", wd.HWHEEL, -120),
        ("right", wd.HWHEEL, 120),
    ],
)
def test_scroll_without_a_pattern_turns_the_wheel(monkeypatch, direction, flag, delta):
    sent = []
    d = _desktop(monkeypatch, FakeUser32())
    monkeypatch.setattr(wd, "_abs", lambda x, y: (x, y))
    monkeypatch.setattr(wd, "_send", lambda *e: sent.extend(e))
    monkeypatch.setattr(d, "_by_pattern", lambda *a: False)
    d.perform(d._nodes[1], Action(op="scroll", target=1, direction=direction))
    assert (sent[-1].mi.dwFlags, sent[-1].mi.mouseData) == (flag, delta & 0xFFFFFFFF)  # no direction scrolls down


def test_long_press_holds_through_the_given_pause_and_always_releases(monkeypatch):

    log = []
    monkeypatch.setattr(wd, "_abs", lambda x, y: (x, y))
    monkeypatch.setattr(wd, "_send", lambda *e: log.append(("send", [i.mi.dwFlags for i in e])))
    d = object.__new__(wd.WindowsDesktop)
    d._nodes, d._roots, d._els = [], {}, []

    def cut(seconds):  # the session ended mid-hold
        log.append(("pause", seconds))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        d.perform(None, Action(op="long_press", x=5, y=6, ms=60000), pause=cut)
    assert log[-2:] == [("pause", 60.0), ("send", [wd.LUP])]  # the button never stays down


def test_window_op_on_own_window_refused(monkeypatch):
    """No target: the foreground window; when it is Clark's own (the border, notices) every window op is refused."""
    for op in ("close", "minimize", "maximize", "restore", "move", "resize", "focus"):
        u = FakeUser32(fg=99)
        d = _desktop(monkeypatch, u)
        res = run_batch(Via(d), 1, [Action(op=op, x=1, y=2, width=3, height=4)], obs(d._nodes))
        assert (res.done, res.stop, res.detail) == (0, "failed", f"Clark will not {op} its own window"), op
        assert u.calls == []


def test_targeted_window_op_with_unknown_root_refused(monkeypatch):
    d = _desktop(monkeypatch, FakeUser32())
    d._roots = {}
    res = run_batch(Via(d), 1, [Action(op="close", target=1)], obs(d._nodes))
    assert (res.done, res.stop) == (0, "failed") and "unknown" in res.detail


def test_wait_text_ignores_typed_values(monkeypatch):
    """Text the model typed sits in an edit field's value: it never satisfies the wait; a label (name) or a
    non-editable value does."""
    from clark.screen import act

    monkeypatch.setattr(act, "WAIT_TEXT_POLL_MS", 1)
    edit = Node(
        i=5,
        parent=0,
        role="edit",
        name="Status",
        value="Saved",
        states=[],
        rect=(0, 0, 1, 1),
        rid=None,
        actions=["set_text"],
    )
    pw = edit.model_copy(update={"i": 6, "name": "Pw", "value": None, "states": ["password"], "actions": []})
    d = FakeDesktop([*NODES, edit, pw])
    res = run_batch(d, 1, [Action(op="wait_text", text="Saved", seconds=0.05)], obs(NODES))
    assert (res.done, res.stop) == (0, "not_found")
    label = node(7, "text", "Saved", parent=0)
    shown = FakeDesktop([*NODES, edit, label])
    assert run_batch(shown, 1, [Action(op="wait_text", text="saved", seconds=0.05)], obs(NODES)).done == 1
    plain = FakeDesktop([*NODES, edit.model_copy(update={"role": "text", "actions": []})])
    assert run_batch(plain, 1, [Action(op="wait_text", text="Saved", seconds=0.05)], obs(NODES)).done == 1


LINK_CASES = json.loads((Path(__file__).parents[4] / "contracts/device/link_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", LINK_CASES, ids=lambda c: repr(c["url"]))
def test_link_cases(case):
    """The shared `open_link` rule (Kotlin `linkOk` reads the same file): characters not legal in a URL are refused,
    since a default browser registered as `"%1"` would split a URL with a `"` into extra arguments."""
    from clark.screen.act import link_ok

    assert link_ok(case["url"]) is case["ok"]


# --- Clark's own app is never operated (its Approve buttons and settings are the owner's) ---------------------------


@pytest.fixture(autouse=True)
def nothing_under_the_pointer(monkeypatch):
    """The computer the tests run on has windows of its own (Clark's app may be one)."""
    monkeypatch.setattr(wd.win32, "window_at", lambda x, y: 0, raising=False)


OWN = 77  # a window of the Clark app: another process than the one that runs the actions


def _beside_clark(monkeypatch, fg=42, at=None, nodes=None, app="clark"):
    """The window OWN is `app`'s, every other one Notepad's; `at` names the window under a point."""
    u = FakeUser32(fg=fg)
    d = _desktop(monkeypatch, u)
    sent = []
    monkeypatch.setattr(wd.uia, "app_of", lambda hwnd: app if hwnd == OWN else "notepad")
    monkeypatch.setattr(wd.win32, "window_at", lambda x, y: (at or {}).get((x, y), 42), raising=False)
    monkeypatch.setattr(wd, "_abs", lambda x, y: (x, y))
    monkeypatch.setattr(wd, "_send", lambda *e: sent.append(e))
    monkeypatch.setattr(wd.os, "startfile", lambda *a: sent.append(a))
    monkeypatch.setattr(d, "_by_pattern", lambda *a: sent.append(a) or True)
    if nodes:
        d._nodes, d._roots = nodes, {0: OWN}
    monkeypatch.setattr(wd.uia, "names", lambda hwnd: [n.name for n in d._nodes], raising=False)
    return d, sent


def _refused(d, sent, action):
    res = run_batch(Via(d), 1, [action], obs(d._nodes))
    assert (res.done, res.stop, res.detail) == (0, "failed", f"Clark will not {action.op} its own window"), action
    assert sent == [], action


def test_no_element_of_clarks_app_is_operated(monkeypatch):
    nodes = [node(0, "window", "Clark"), node(1, "button", "Approve", parent=0)]
    for op in (
        "click",
        "double_click",
        "right_click",
        "set_text",
        "toggle",
        "expand",
        "select",
        "scroll",
        "type",
        "long_press",
    ):
        d, sent = _beside_clark(monkeypatch, nodes=nodes)
        _refused(d, sent, Action(op=op, target=1, text="x"))


def test_no_key_goes_to_clarks_app(monkeypatch):
    for action in (Action(op="key", keys="enter"), Action(op="type", text="x"), Action(op="back")):
        d, sent = _beside_clark(monkeypatch, fg=OWN)
        _refused(d, sent, action)


def test_no_press_lands_on_clarks_app(monkeypatch):
    """A Clark card may lie over another program's window: the window under the pointer decides."""
    for action in (
        Action(op="click_at", x=5, y=6),
        Action(op="long_press", x=5, y=6),
        Action(op="click", target=1),
        Action(op="drag", x=5, y=6, x2=1, y2=1),
        Action(op="drag", x=1, y=1, x2=5, y2=6),
    ):
        d, sent = _beside_clark(monkeypatch, at={(5, 6): OWN})
        d._nodes[1] = d._nodes[1].model_copy(update={"rect": [0, 0, 10, 12]})
        _refused(d, sent, action)


def test_clarks_toast_is_not_operated_and_another_programs_is(monkeypatch):
    """Windows' own toast host shows Clark's Approve button while the Clark app is closed."""
    for name, mine in (("New notification from Clark, Approval needed", True), ("New notification from Mail", False)):
        nodes = [node(0, "window", name), node(1, "button", "Approve", parent=0)]
        d, sent = _beside_clark(monkeypatch, nodes=nodes, app="shellexperiencehost")
        if mine:
            _refused(d, sent, Action(op="click", target=1))
        else:
            assert run_batch(Via(d), 1, [Action(op="click", target=1)], obs(d._nodes)).done == 1


def test_a_target_elsewhere_does_not_hide_where_the_input_goes(monkeypatch):
    """`key`, `back` and typing go to the foreground window and `click_at` and `drag` to their points, target or not."""
    for action in (
        Action(op="key", keys="enter", target=1),
        Action(op="back", target=1),
        Action(op="type", text="x", target=1),
    ):
        d, sent = _beside_clark(monkeypatch, fg=OWN)
        _refused(d, sent, action)
    for action in (Action(op="click_at", x=5, y=6, target=1), Action(op="drag", x=1, y=1, x2=5, y2=6, target=1)):
        d, sent = _beside_clark(monkeypatch, at={(5, 6): OWN})
        d._nodes[1] = d._nodes[1].model_copy(update={"rect": (0, 0, 2, 2)})
        _refused(d, sent, action)


def test_set_text_by_keyboard_never_types_into_clarks_app(monkeypatch):
    """No value pattern: the click did not bring the target's window forward, so the keys would go to Clark's."""
    d, _ = _beside_clark(monkeypatch, fg=OWN)
    typed = []
    monkeypatch.setattr(d, "_by_pattern", lambda *a: False)
    monkeypatch.setattr(wd, "_press", typed.append)
    monkeypatch.setattr(wd, "_type", lambda text, guard=None: typed.append(text))
    res = run_batch(Via(d), 1, [Action(op="set_text", target=1, text="x")], obs(d._nodes))
    assert (res.done, res.stop, typed) == (0, "failed", [])


def test_a_toast_that_came_after_the_read_is_seen(monkeypatch):
    """Windows shows the next toast in the same window: what it shows now decides, and unreadable counts as Clark's."""
    nodes = [node(0, "window", "New notification from Mail"), node(1, "button", "Open", parent=0)]
    for now in (
        ["New notification", "New notification from Clark, Approval needed"],
        [],
        ["New notification"],
        ["New notification", ""],
    ):
        for action in (Action(op="click", target=1), Action(op="click_at", x=5, y=6)):
            d, sent = _beside_clark(monkeypatch, at={(5, 6): OWN}, nodes=nodes, app="shellexperiencehost")
            monkeypatch.setattr(wd.uia, "names", lambda hwnd, now=now: now, raising=False)
            _refused(d, sent, action)


def test_clarks_app_is_not_opened(monkeypatch):
    for name in ("Clark", "clark.exe"):
        d, sent = _beside_clark(monkeypatch)
        _refused(d, sent, Action(op="open_app", app=name))


def test_leaving_clarks_app_works(monkeypatch):
    for action in (
        Action(op="home"),
        Action(op="open_app", app="notepad"),
        Action(op="open_link", url="https://a.com"),
        Action(op="click", target=1),
    ):
        d, sent = _beside_clark(monkeypatch, fg=OWN)
        assert run_batch(Via(d), 1, [action], obs(d._nodes)).done == 1 and sent, action
