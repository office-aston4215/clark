"""The workspace's dependency direction: clark-shared <- clark-windows <- clark-core, which package imports which, and
no import cycle."""

import ast
from graphlib import TopologicalSorter
from pathlib import Path

REPO = Path(__file__).parents[2]
SRC = {
    name: REPO / folder / "src" / "clark"
    for name, folder in (("shared", "shared"), ("windows", "clients/windows"), ("core", "core"))
}
MAY_IMPORT = {"shared": {"shared"}, "windows": {"shared", "windows"}}


def _imports(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            # `from clark.kernel import proc` names the package in `module`; `from clark import x` names it in `names`
            yield from (
                [(node.lineno, f"clark.{a.name}") for a in node.names]
                if node.module == "clark"
                else [(node.lineno, node.module)]
            )
        elif isinstance(node, ast.Import):
            yield from ((node.lineno, a.name) for a in node.names)


def test_members_import_only_what_they_depend_on():
    owner = {p.stem if p.is_file() else p.name: m for m, root in SRC.items() for p in root.iterdir()}
    violations = []
    for member, allowed in MAY_IMPORT.items():
        for path in SRC[member].rglob("*.py"):
            for line, module in _imports(path):
                parts = module.split(".")
                if parts[0] == "clark" and len(parts) > 1 and owner.get(parts[1], member) not in allowed:
                    violations.append(f"{path.relative_to(REPO)}:{line}: {module}")
    assert not violations, "\n".join(violations)


# package -> the packages it imports besides itself, `common` and `protocol`. A new pair is
# a decision: add it here. No package may reach itself again, not even by an import inside a function.
PACKAGES = {
    "protocol": set(),
    "common": set(),
    "screen": set(),
    "device": {"screen"},
    # Core's base: no process package
    "kernel": set(),
    "external": {"kernel"},
    "connectors": {"kernel"},
    "documents": {"kernel"},
    "providers": {"kernel", "external"},
    # the processes
    "trigger": {"kernel"},
    "notifier": {"kernel", "external"},
    "device_link": {"kernel"},
    "computer_use": {"kernel", "device", "screen"},
    "browser": {"kernel", "connectors", "device"},
    "voice": {"kernel", "device"},
    "backup": {"kernel", "device", "external"},
    "memory": {"kernel", "connectors", "documents", "providers", "trigger"},
    "system": {"kernel", "documents", "notifier", "trigger"},
    "agent": {
        "kernel",
        "connectors",
        "documents",
        "providers",
        "memory",
        "trigger",
        "device_link",
        "device",
        "screen",
        "browser",
    },
    "mcp_host": {"kernel", "agent"},  # it starts a server and speaks to it with the Agents' own connector
    # what starts, shows or installs the others
    "supervisor": {"kernel", "external", "agent", "device"},
    "ui_api": {
        "kernel",
        "connectors",
        "external",
        "providers",
        "agent",
        "backup",
        "device",
        "memory",
        "supervisor",
        "trigger",
        "voice",
    },
    "setup": {"kernel", "external", "backup", "device", "memory", "voice"},
}


def _graph(type_checking: bool) -> dict[str, set[str]]:
    """module -> the Clark modules it imports, inside functions too; `type_checking`: also those under TYPE_CHECKING."""
    files = {
        ".".join(p.relative_to(root.parent).with_suffix("").parts).removesuffix(".__init__"): p
        for root in SRC.values()
        for p in root.rglob("*.py")
    }
    graph = {}
    for name, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skipped = (
            set()
            if type_checking
            else {
                n
                for i in ast.walk(tree)
                if isinstance(i, ast.If) and ast.unparse(i.test) == "TYPE_CHECKING"
                for b in i.body
                for n in ast.walk(b)
            }
        )
        found = set()
        for node in ast.walk(tree):
            if node in skipped:
                continue
            if isinstance(node, ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0 and node.module, f"{path}:{node.lineno}: a relative import"
                found |= {m if (m := f"{node.module}.{a.name}") in files else node.module for a in node.names}
        graph[name] = {m for m in found if m in files and m != name}
    return graph


def test_packages_import_only_the_pairs_listed():
    actual = {name: set() for name in PACKAGES}
    for module, imported in _graph(type_checking=True).items():
        package = module.split(".")[1]
        actual[package] |= {m.split(".")[1] for m in imported if m != "clark.common"} - {package}
    for package, imported in actual.items():
        if package not in ("common", "protocol"):
            imported -= {"common", "protocol"}
    assert actual == PACKAGES
    TopologicalSorter(PACKAGES).prepare()  # CycleError names the packages of a cycle


def test_no_module_imports_itself_through_others():
    TopologicalSorter(_graph(type_checking=False)).prepare()
