"""The difference between two states of a view, as the edits a `ui.Patch` carries. An edit names one place by its `path`
(keys and list indexes) and does one thing there: `set` a value (the only one whose place may be new), `drop` a key,
`append` to a text, or `cut` items from a list `at` an index and `put` others there. Edits apply in order. `vectors` is
written to contracts/ui/patch.json, which the Kotlin tests apply with the app's own code (Patch.kt)."""

import copy
import random
from collections.abc import Sequence
from difflib import SequenceMatcher
from itertools import pairwise
from typing import Any

NAMES = ("id", "slug", "name")  # what tells a list's items apart, the first that all of them have


def edits(old: Any, new: Any) -> list[dict[str, Any]]:
    """What makes `new` of `old`; both as `json.loads` gives them."""
    out: list[dict[str, Any]] = []
    _compare(old, new, [], out)
    return out


def _compare(old: Any, new: Any, path: list, out: list) -> None:
    if old == new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        out += [{"path": [*path, k], "drop": True} for k in old if k not in new]
        for k, v in new.items():
            if k in old:
                _compare(old[k], v, [*path, k], out)
            else:
                out.append({"path": [*path, k], "set": v})
    elif isinstance(old, list) and isinstance(new, list):
        for _, i, i_end, j, j_end in reversed(_blocks(old, new)):  # from the end: an edit moves no index still to come
            if i_end - i == j_end - j:
                for n in range(i_end - i):
                    _compare(old[i + n], new[j + n], [*path, i + n], out)
            else:
                out.append({"path": path, "at": i, "cut": i_end - i, "put": new[j:j_end]})
    elif isinstance(old, str) and isinstance(new, str) and old and new.startswith(old):
        out.append({"path": path, "append": new[len(old) :]})
    else:
        out.append({"path": path, "set": new})


def _blocks(old: list, new: list) -> Sequence[tuple[str, int, int, int, int]]:
    """Which part of `old` became which part of `new`: items of one name belong together, others go by their place."""
    for name in NAMES:
        a, b = ([i.get(name) if isinstance(i, dict) else None for i in items] for items in (old, new))
        if all(isinstance(i, str) for i in a + b) and len(set(a)) == len(a) and len(set(b)) == len(b):
            return SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    shorter = min(len(old), len(new))
    head = next((n for n in range(shorter) if old[n] != new[n]), shorter)
    tail = next((n for n in range(shorter - head) if old[-1 - n] != new[-1 - n]), shorter - head)
    return [("replace", head, len(old) - tail, head, len(new) - tail)]


def applied(data: Any, changes: list[dict[str, Any]]) -> Any:
    """`data` after the edits; `data` itself stays as it was."""
    for edit in changes:
        data = _edited(data, edit["path"], edit)
    return data


def _edited(node: Any, path: list, edit: dict[str, Any]) -> Any:
    if not path:
        if "set" in edit:
            return edit["set"]
        if "append" in edit:
            return node + edit["append"]
        return node[: edit["at"]] + edit["put"] + node[edit["at"] + edit["cut"] :]
    key, *rest = path
    if "drop" in edit and not rest:
        return {k: v for k, v in node.items() if k != key}
    child = None if "set" in edit and not rest else node[key]
    if isinstance(node, list):
        return [*node[:key], _edited(child, rest, edit), *node[key + 1 :]]
    return {**node, key: _edited(child, rest, edit)}


def changes(seed: int, steps: int) -> list[dict[str, Any]]:
    """A made-up view and its state after each of `steps` random changes."""
    r, made = random.Random(seed), 0

    def value(depth: int) -> Any:
        nonlocal made
        kind = r.randrange(9 if depth < 3 else 6)
        if kind == 6:
            return {k: value(depth + 1) for k in "abc"[: r.randrange(4)]}
        if kind == 7:
            return [value(depth + 1) for _ in range(r.randrange(4))]
        if kind == 8:
            made += 4
            return [{"id": f"i{made - n}", "text": "한글 \n", "n": value(depth + 1)} for n in range(r.randrange(1, 5))]
        return (None, True, r.randrange(-9, 9), r.randrange(9) / 4, "", 'a "word" 🙂')[kind]

    def change(node: Any, depth: int) -> Any:
        if isinstance(node, dict) and node and r.random() < 0.85:
            key = r.choice(list(node))
            node[key] = change(node[key], depth + 1)
        elif isinstance(node, list) and node and r.random() < 0.6:
            at = r.randrange(len(node))
            node[at] = change(node[at], depth + 1)
        elif isinstance(node, dict):
            key = r.choice("abcdef")
            if node.pop(key, None) is None:
                node[key] = value(depth + 1)
        elif isinstance(node, list):
            what, at = r.randrange(4), r.randrange(len(node) + 1)
            if what == 0:
                del node[at : at + 2]
            elif what == 1:
                node.reverse()
            else:  # a page: something new, and the oldest falls off its end
                node.insert(at, value(depth + 1))
                del node[6:]
        elif isinstance(node, str):
            return node + r.choice([" more", "é", "\\"]) if r.random() < 0.8 else "other"
        else:
            return value(depth)
        return node

    state = {"items": [{"id": "i0", "text": "one"}], "list": [1, 2, 3], "b": {"a": {}}, "text": "Hello"}
    out = [copy.deepcopy(state)]
    for _ in range(steps):
        state = change(state, 0)
        out.append(copy.deepcopy(state))
    return out


def vectors() -> dict[str, Any]:
    states = changes(1, 60)
    return {"first": states[0], "steps": [{"edits": edits(a, b), "data": b} for a, b in pairwise(states)]}
