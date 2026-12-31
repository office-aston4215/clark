import importlib.util
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "db_squash_mark", Path(__file__).parents[2] / "scripts" / "db_squash_mark.py"
)
mark = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mark)


def test_a_marked_database_with_later_migrations_is_left_alone(monkeypatch, capsys):
    """The baseline is the oldest migration file, however many follow it."""
    asked = []
    rows = ["010000 v1_0_0", "010100 later"]
    monkeypatch.setattr(mark, "psql", lambda container, sql: asked.append(sql) or rows)
    monkeypatch.setattr(sys, "argv", ["db_squash_mark.py", "scratch"])
    assert mark.main() == 0
    assert "Already marked" in capsys.readouterr().out
    assert len(asked) == 1 and asked[0].startswith("select")  # it only read the history


@pytest.mark.parametrize(
    ("versions", "result"),
    [
        (["000900", "000901", "000902", "000903"], 0),
        (["000900", "000901", "000902"], 1),  # its schema is not the baseline's yet
        (["000900", "000901", "000902", "000903", "000904"], 1),
        (["20261218100000", "20261230000100"], 1),
        ([], 1),
    ],
)
def test_only_the_history_that_was_squashed_is_replaced(monkeypatch, capsys, versions, result):
    asked = []
    monkeypatch.setattr(mark, "psql", lambda container, sql: asked.append(sql) or [f"{v} x" for v in versions])
    monkeypatch.setattr(sys, "argv", ["db_squash_mark.py", "scratch"])
    assert mark.main() == result
    writes = [sql for sql in asked if "delete from" in sql]
    assert len(writes) == (result == 0)
    assert all("'010000', 'v1_0_0'" in sql for sql in writes)
