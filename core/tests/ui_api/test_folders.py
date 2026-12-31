"""The folder picker's list: folders only, no link followed, nothing off this computer's drives."""

import subprocess

import pytest

from clark.ui_api import folders, ops


def test_a_folder_lists_its_folders_and_no_file_or_link(tmp_path):
    for name in ("b", "A", "real"):
        (tmp_path / name).mkdir()
    (tmp_path / "notes.txt").write_text("x")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "link"), str(tmp_path / "real")], check=True)
    subprocess.run(["attrib", "+h", str(tmp_path / "real")], check=True)
    got = folders.listing(str(tmp_path))
    assert [f["name"] for f in got["folders"]] == ["A", "b"]
    assert (got["path"], got["parent"], got["more"]) == (str(tmp_path), str(tmp_path.parent), False)
    with pytest.raises(ops.OpError, match="link"):
        folders.listing(str(tmp_path / "link"))
    with pytest.raises(ops.OpError) as gone:
        folders.listing(str(tmp_path / "none"))
    assert gone.value.code == "not_found"


@pytest.mark.parametrize("path", ["", "notes", r"C:notes", r"\\server\share", r"\\?\C:\Users", r"C:\Users\..", "/etc"])
def test_a_path_off_the_local_drives_is_refused(path):
    with pytest.raises(ops.OpError) as e:
        folders.listing(path)
    assert e.value.code == "invalid"


def test_the_starting_places_are_folders_that_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(folders, "_user_folders", lambda: [("Desktop", str(tmp_path)), ("Gone", str(tmp_path / "x"))])
    got = folders.places()
    assert got["path"] is None and got["folders"][0] == {"name": "Desktop", "path": str(tmp_path)}
    assert "Gone" not in [f["name"] for f in got["folders"]] and "C:\\" in [f["path"] for f in got["folders"]]
