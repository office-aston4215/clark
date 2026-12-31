"""The accessibility tree as text for the model, and the locators recipes store. Pure: Windows and Android alike."""

import json
from dataclasses import dataclass

from clark.protocol.contracts import Node


def _kept(n: Node) -> bool:
    return bool(n.name or n.value or n.actions or "password" in n.states)


def render(nodes: list[Node]) -> str:
    """One line per kept node: `[i] role "name" value="…" state…`, two spaces per kept ancestor. A node with no name,
    value or action is folded: its children move up a level. A password shows `[password]`, never a value."""
    by_i = {n.i: n for n in nodes}
    depth: dict[int, int] = {}  # kept ancestors above the node
    lines = []
    for n in nodes:
        above = depth[n.parent] + _kept(by_i[n.parent]) if n.parent is not None else 0
        depth[n.i] = above
        if not _kept(n):
            continue
        parts = [f"[{n.i}]", n.role]
        if n.name:
            parts.append(json.dumps(n.name, ensure_ascii=False))
        if n.value is not None and "password" not in n.states:
            parts.append(f"value={json.dumps(n.value, ensure_ascii=False)}")
        parts += ["[password]" if s == "password" else s for s in n.states]
        if n.monitor is not None:
            parts.append(f"monitor={n.monitor}")
        lines.append("  " * above + " ".join(parts))
    return "\n".join(lines)


@dataclass
class Locator:
    """How a recipe finds an element again: id, else role and name, else role and the roles from the window."""

    role: str
    name: str
    rid: str | None
    path: list[str]


def _path(by_i: dict[int, Node], n: Node) -> list[str]:
    path = [n.role]
    while n.parent is not None:
        n = by_i[n.parent]
        path.append(n.role)
    return path[::-1]


def locator(nodes: list[Node], i: int) -> Locator:
    by_i = {n.i: n for n in nodes}
    n = by_i[i]
    return Locator(n.role, n.name, n.rid, _path(by_i, n))


def find(nodes: list[Node], loc: Locator) -> list[int]:
    """Indices of every match, by the first rule that matches anything: rid, role and name, role and path."""
    by_i = {n.i: n for n in nodes}
    paths = {i: _path(by_i, n) for i, n in by_i.items()}
    rules = [
        lambda n: loc.rid is not None and n.rid == loc.rid,
        lambda n: n.role == loc.role and n.name == loc.name,
        lambda n: n.role == loc.role and paths[n.i] == loc.path,
    ]
    for rule in rules:
        hits = [i for i, n in by_i.items() if rule(n)]
        if hits:
            return hits
    return []
