"""scripts/test_stack.py lowers the priority of clark-test's containers, and never touches another project's."""

import importlib.util
import subprocess

import pytest

from clark.common.runtime import REPO_ROOT

# By path: core/tests/supervisor has a test_stack too, and the first one imported would win.
SPEC = importlib.util.spec_from_file_location("clark_test_stack", REPO_ROOT / "scripts" / "test_stack.py")
test_stack = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(test_stack)


@pytest.fixture
def docker(monkeypatch):
    """`docker ps` answers `names`; every other command is recorded."""
    calls, names = [], []

    def wsl(*args, input=None):
        if args[:2] == ("docker", "ps"):
            return subprocess.CompletedProcess(args, 0, "\n".join(names).encode(), b"")
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(test_stack, "wsl", wsl)
    return names, calls


def test_only_the_test_projects_containers_change(docker):
    names, calls = docker
    names += ["supabase_db_clark-test", "supabase_rest_clark-test"]
    test_stack.yield_to_installed()
    update, sql = calls
    assert update[:2] == ("docker", "update") and list(update[4:]) == names
    assert sql[:3] == ("docker", "exec", "supabase_db_clark-test")


@pytest.mark.parametrize(
    "found",
    [
        [],
        ["supabase_rest_clark-test"],
        ["supabase_db_clark"],
        ["supabase_db_clark-test", "supabase_db_clark"],
        ["supabase_db_clark-test", "supabase_db_other-clark-test2"],
    ],
)
def test_an_unexpected_container_changes_nothing(docker, found):
    names, calls = docker
    names += found
    with pytest.raises(RuntimeError, match="none was changed"):
        test_stack.yield_to_installed()
    assert calls == []
