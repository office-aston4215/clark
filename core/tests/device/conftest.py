import pytest

from clark.device import outbox


@pytest.fixture(autouse=True)
def private_outbox(tmp_path, monkeypatch):
    """No test touches the installed app's files: data/device/outbox.json, and device.json and session.lock."""
    monkeypatch.setattr(outbox, "OUTBOX_PATH", tmp_path / "outbox.json")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
