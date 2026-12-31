import hashlib

import keyring
import pytest

from clark.external import tunnel

TOKEN = "fake-tunnel-token-value"


@pytest.fixture
def runtime():
    return tunnel.RUNTIME_DIR  # a tmp folder per test (conftest)


def test_install_places_the_pinned_exe(runtime, monkeypatch):
    data = b"MZ"
    monkeypatch.setattr(tunnel, "SHA256", hashlib.sha256(data).hexdigest())
    urls = []

    def fetch(url, path):
        urls.append(url)
        path.write_bytes(data)

    exe = tunnel.install(fetch=fetch)
    assert exe == runtime / "cloudflared-2026.12.0.exe" == tunnel.exe()
    assert urls == [
        "https://github.com/cloudflare/cloudflared/releases/download/2026.12.0/cloudflared-windows-amd64.exe"
    ]
    assert [p.name for p in runtime.iterdir()] == [exe.name]
    assert tunnel.install(fetch=lambda url, path: pytest.fail("fetched again")) == exe


def test_install_refuses_wrong_digest(runtime):
    with pytest.raises(ValueError, match="SHA-256"):
        tunnel.install(fetch=lambda url, path: path.write_bytes(b"not cloudflared"))
    assert tunnel.exe() is None
    assert list(runtime.iterdir()) == []  # the .part is gone too


def test_argv_is_cloudflared_without_token(runtime, monkeypatch):
    monkeypatch.setattr(keyring, "get_password", lambda service, name: TOKEN)
    assert tunnel.argv() is None  # no exe
    runtime.mkdir()
    exe = runtime / "cloudflared-2026.12.0.exe"
    exe.write_bytes(b"MZ")
    argv = tunnel.argv()
    assert argv == [str(exe), "tunnel", "--no-autoupdate", "--metrics", "127.0.0.1:56327", "run"]
    assert not any(TOKEN in a for a in argv)
    assert tunnel.env() == {"TUNNEL_TOKEN": TOKEN}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: None)
    assert tunnel.argv() is None  # no token
