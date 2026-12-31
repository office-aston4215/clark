import json
from pathlib import Path

import pytest

from clark.protocol.contracts import Node
from clark.protocol.tree import Locator, find, locator, render

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> list[Node]:
    return [Node(**n) for n in json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))]


def node(i, parent, role, name="", value=None, states=(), rid=None, actions=()):
    return Node(
        i=i,
        parent=parent,
        role=role,
        name=name,
        value=value,
        states=list(states),
        rect=(0, 0, 1, 1),
        rid=rid,
        actions=list(actions),
    )


def test_render_folds_empty_nodes():
    nodes = load("notepad")
    out = render(nodes)
    lines = out.splitlines()
    # the pane and group wrappers have no name, value or action: gone, and the edit moves up two levels
    assert not any(" pane " in line or " group " in line for line in lines)
    edit = next(line for line in lines if " edit " in line)
    assert edit == '  [13] edit "Text editor" value="Hello from the test\\nsecond line" focused'
    assert len(lines) < len(nodes)
    # an unnamed status text is dropped, its named siblings stay
    assert '"Ln 2, Col 12"' in out and '""' not in out


def test_render_hides_password():
    nodes = load("settings")
    out = render(nodes)
    line = next(line for line in out.splitlines() if "Network security key" in line)
    assert "[password]" in line and "value=" not in line
    assert "password" not in line.replace("[password]", "").replace("Network security key", "")


def test_render_indents_by_depth():
    nodes = [
        node(0, None, "window", "W"),
        node(1, 0, "pane"),  # folded
        node(2, 1, "list", "L", actions=["scroll"]),
        node(3, 2, "listitem", "A", actions=["click"], states=["selected", "disabled"]),
    ]
    assert render(nodes).splitlines() == [
        '[0] window "W"',
        '  [2] list "L"',
        '    [3] listitem "A" selected disabled',
    ]


def test_find_prefers_rid():
    nodes = [
        node(0, None, "window", "W"),
        node(1, 0, "button", "OK", rid="ok", actions=["click"]),
        node(2, 0, "button", "OK", rid="other", actions=["click"]),
    ]
    loc = locator(nodes, 1)
    assert loc == Locator(role="button", name="OK", rid="ok", path=["window", "button"])
    assert find(nodes, loc) == [1]
    # no rid on the node: role and name, which matches both
    assert find(nodes, Locator("button", "OK", None, ["window", "button"])) == [1, 2]
    # a rid that no longer exists falls back to role and name
    assert find(nodes, Locator("button", "OK", "gone", ["window", "button"])) == [1, 2]


def test_find_returns_all_matches():
    nodes = load("explorer")
    two = [i for i, n in enumerate(nodes) if n.role == "listitem"]
    assert len(two) == 4
    # role and path alone (name changed): every listitem under the same path
    loc = Locator("listitem", "renamed", None, list(locator(nodes, two[0]).path))
    assert find(nodes, loc) == two
    assert find(nodes, Locator("listitem", "nothing", None, ["window", "nothing"])) == []
    assert find(nodes, locator(nodes, two[1])) == [two[1]]


@pytest.mark.parametrize("name", ["notepad", "explorer", "settings", "phone_settings"])
def test_fixtures_render(name):
    nodes = load(name)
    assert all(n.i == k for k, n in enumerate(nodes))
    assert render(nodes).startswith("[0] window")


def test_render_names_monitor():
    root = node(0, None, "window", "W").model_copy(update={"monitor": 1})
    assert render([root, node(1, 0, "button", "OK", actions=["click"])]).splitlines() == [
        '[0] window "W" monitor=1',
        '  [1] button "OK"',
    ]
