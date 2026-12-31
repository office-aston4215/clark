"""The edits between two states of a view (`protocol.patch`): applied to the old one they give the new one."""

import copy

import pytest

from clark.protocol import patch


@pytest.mark.parametrize("seed", range(20))
def test_random_changes_patched_one_after_another_give_the_whole_view(seed):
    states = patch.changes(seed, 100)
    held = states[0]
    for state in states[1:]:
        before = copy.deepcopy(held)
        after = patch.applied(held, patch.edits(held, state))
        assert after == state
        assert held == before  # other watches hold the same data
        held = after


def test_only_what_changed_is_named():
    old = {"items": [{"id": "b", "body": "Hel"}, {"id": "a", "body": "x"}], "days": [1, 2, 3], "gone": 1}
    new = {"items": [{"id": "c", "body": ""}, {"id": "b", "body": "Hello"}], "days": [1, 5, 3], "new": None}
    assert patch.edits(old, new) == [
        {"path": ["gone"], "drop": True},
        {"path": ["items"], "at": 1, "cut": 1, "put": []},
        {"path": ["items", 0, "body"], "append": "lo"},
        {"path": ["items"], "at": 0, "cut": 0, "put": [{"id": "c", "body": ""}]},
        {"path": ["days", 1], "set": 5},
        {"path": ["new"], "set": None},
    ]
