"""The documents hold together: a relative link leads to a file, a cited decision is in docs/decisions.md."""

import re
import subprocess

from clark.common.runtime import REPO_ROOT

LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)")
CITED = re.compile(r"\bD-[A-Z]{1,2}\b")
DECIDED = re.compile(r"^- \*\*(D-[A-Z]{1,2})\b", re.MULTILINE)
SOURCES = {".cmd", ".js", ".kt", ".kts", ".md", ".mjs", ".ps1", ".py", ".sh", ".sql", ".toml", ".xml"}


def tracked() -> dict[str, str]:
    """Path to text of every source file and document in git, new ones included; tool folders are not Clark's."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    paths = [REPO_ROOT / name for name in out.split("\0") if name and not name.startswith((".agents/", ".claude/"))]
    return {
        p.relative_to(REPO_ROOT).as_posix(): p.read_text(encoding="utf-8")
        for p in paths
        if p.suffix in SOURCES and p.is_file()
    }


def broken_links(files: dict[str, str]) -> list[str]:
    return [
        f"{name}: {target}"
        for name, text in files.items()
        if name.endswith(".md")
        for target in LINK.findall(text)
        if "://" not in target
        and not target.startswith("mailto:")
        and not (REPO_ROOT / name).parent.joinpath(target).exists()
    ]


def unknown_decisions(files: dict[str, str]) -> list[str]:
    known = set(DECIDED.findall(files["docs/decisions.md"]))
    return [f"{name}: {cited}" for name, text in files.items() for cited in sorted(set(CITED.findall(text)) - known)]


def test_links_and_decisions():
    files = tracked()
    assert broken_links(files) == []
    assert unknown_decisions(files) == []


def test_a_break_is_found():
    planted = "D-" + "ZZ"  # put together here, so this file does not cite it
    files = {
        "docs/decisions.md": "- **D-A** (2026-12-08). x",
        "docs/x.md": f"[here](decisions.md#open) [web](https://example.com/a) [gone](gone.md) D-A {planted}",
    }
    assert broken_links(files) == ["docs/x.md: gone.md"]
    assert unknown_decisions(files) == [f"docs/x.md: {planted}"]
