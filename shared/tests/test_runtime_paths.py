from clark.common import runtime


def test_previous_clarks_environment_variable_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("CLARK_DATA_DIR", str(tmp_path / "previous-clark"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-config"))
    assert runtime.data_root() == runtime.REPO_ROOT / "data"
