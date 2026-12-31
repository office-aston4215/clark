"""contracts/device/batch_cases.json: the batch outcomes the Android `runBatch` must give too (ActionsTest reads it)."""

import json
from pathlib import Path

import pytest

from clark.protocol.contracts import Action, Node, Observation
from clark.screen.act import run_batch

CASES = json.loads((Path(__file__).parents[4] / "contracts/device/batch_cases.json").read_text(encoding="utf-8"))
NODES = [Node.model_validate(n) for n in CASES["nodes"]]


def screen(changes: dict) -> list[Node]:
    """The nodes with a case's `now` applied: index -> changed fields, or null for a node gone."""
    out = []
    for n in NODES:
        change = changes.get(str(n.i), {})
        if change is not None:
            out.append(n.model_copy(update=change))
    return out


class Desktop:
    def __init__(self, nodes):
        self.nodes = nodes

    def read(self):
        return Observation(app="notes", host=None, nodes=self.nodes, screenshot=False, width=400, height=800, seq=0)

    def read_window(self, _root):
        return self.read()

    def perform(self, _n, _a): ...

    def settle(self, _final): ...

    def address(self):
        return None

    def app(self):
        return "notes"

    def in_app(self, _i):
        return True

    def own_foreground(self):
        return False


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["name"])
def test_batch_case(case):
    last = Desktop(NODES).read()
    actions = [Action.model_validate(a) for a in case["actions"]]
    res = run_batch(Desktop(screen(case.get("now", {}))), 1, actions, last)
    assert (res.done, res.stop) == (case["done"], case["stop"]), res.detail
