import dataclasses
import io
import json

import pytest

from clark.common import hosted
from clark.device import link, ui_session

CONFIG = {
    "url": "wss://x/devices",
    "device_id": "dev-1",
    "name": "pc",
    "hosted_url": "https://h.supabase.co",
    "publishable_key": "pk",
}
STORED = (link.KEYRING_SERVICE, link.SESSION_KEY)


@pytest.fixture
def store(monkeypatch, tmp_path):
    kept = {}
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # session.lock beside device.json
    monkeypatch.setattr(link.keyring, "get_password", lambda s, n: kept.get((s, n)))
    monkeypatch.setattr(link.keyring, "set_password", lambda s, n, v: kept.__setitem__((s, n), v))
    monkeypatch.setattr(link, "load_config", lambda: CONFIG)
    return kept


def test_token_refreshes_the_device_session_stores_the_rotation_and_prints_json(store, monkeypatch):
    store[STORED] = json.dumps({"refresh_token": "r1", "user_id": "u"})
    seen = []

    def refresh(url, key, refresh_token):
        seen.append((url, key, refresh_token))
        return hosted.Session("access", "r2", 1234, "u")

    monkeypatch.setattr(hosted, "refresh", refresh)
    out = io.StringIO()
    assert ui_session.token(out) == 0
    assert seen == [("https://h.supabase.co", "pk", "r1")]
    assert json.loads(store[STORED])["refresh_token"] == "r2"
    assert json.loads(out.getvalue()) == {"access_token": "access", "expires_at": 1234, "device_id": "dev-1"}


def test_no_session_is_an_error_without_output(store):
    out = io.StringIO()
    assert ui_session.token(out) == 1
    assert out.getvalue() == ""


def test_device_refreshes_from_the_token_the_app_rotated_last(store, monkeypatch):
    """One session, two processes: `device` never spends a refresh token `ui-token` already spent."""
    store[STORED] = json.dumps({"refresh_token": "r1", "user_id": "u"})
    seen = []
    monkeypatch.setattr(
        hosted,
        "refresh",
        lambda url, key, token: seen.append(token) or hosted.Session("a", f"r{len(seen) + 1}", 9, "u"),
    )
    device = link.Device.__new__(link.Device)
    device.config, device.session = CONFIG, hosted.Session("old", "r1", 0, "u")
    assert ui_session.token(io.StringIO()) == 0  # the app: r1 -> r2
    device._refresh_shared()  # the device, still holding r1, refreshes with r2
    assert seen == ["r1", "r2"] and device.session == dataclasses.replace(device.session, refresh_token="r3")
    assert json.loads(store[STORED])["refresh_token"] == "r3"
