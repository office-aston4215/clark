import os

from clark.documents.cache import prune_ingest


def test_prune_removes_old_files_only(tmp_path):
    old, young = tmp_path / "parsed-a.txt", tmp_path / "web-b.pdf"
    old.write_text("x")
    young.write_text("x")
    os.utime(old, (1, 1))
    assert prune_ingest(tmp_path) == 1 and not old.exists() and young.exists()
    assert prune_ingest(tmp_path / "missing") == 0
