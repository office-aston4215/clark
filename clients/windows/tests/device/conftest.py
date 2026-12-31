import keyring
import pytest

from clark.device import outbox


@pytest.fixture(autouse=True)
def private_files(tmp_path, monkeypatch):
    """No test touches the installed app's files or session: the link reads device.json and keyring while it runs."""
    monkeypatch.setattr(outbox, "OUTBOX_PATH", tmp_path / "outbox.json")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    stored = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: stored.get((service, name)))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: stored.update({(service, name): value}))
    monkeypatch.setattr(keyring, "delete_password", lambda service, name: stored.pop((service, name)))
