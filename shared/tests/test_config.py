import json

import pytest

from clark.common import config


@pytest.fixture
def stored(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: path)
    return lambda **public: path.write_text(json.dumps(public), encoding="utf-8")


def test_an_install_that_names_no_host_keeps_todays(stored):
    assert (config.api_host(), config.site()) == ("clark.aston4215.com", "https://aston4215.com")
    stored(mode="local", data_dir="D:\\data")
    assert (config.api_host(), config.site()) == ("clark.aston4215.com", "https://aston4215.com")


def test_setup_run_again_keeps_the_hosts_and_the_data_folder(stored, monkeypatch):
    monkeypatch.setattr(config.keyring, "set_password", lambda *a: None)
    own = {"data_dir": "D:\\data", "api_host": "api.example.com", "site": "https://example.com"}
    stored(**own, llm_build="vulkan")
    config.Config("local", "a", "b", "c", "d").save()
    assert config.stored_public() == {"mode": "local", "api_url": "a", "auth_url": "d", **own}
    assert (config.api_host(), config.site()) == ("api.example.com", "https://example.com")


def test_an_address_may_end_in_an_accounts_ten_characters(stored):
    stored(api_host="clark.example.com/abcdefghij")
    assert config.api_host() == "clark.example.com/abcdefghij"


@pytest.mark.parametrize(
    "value",
    [
        "https://api.example.com",
        "api.example.com/x",
        "api.example.com/abcdefgh10",
        "api.example.com/abcdefghij/",
        "api.example.com/abcdefghij/x",
        "a@b.com",
        "*",
        "localhost",
        5,
    ],
)
def test_a_malformed_tunnel_host_is_an_error(stored, value):
    stored(api_host=value)
    with pytest.raises(ValueError, match="api_host"):
        config.api_host()


@pytest.mark.parametrize("value", ["http://example.com", "https://example.com/", "example.com", "*", "https://a@b.com"])
def test_a_malformed_site_is_an_error(stored, value):
    stored(site=value)
    with pytest.raises(ValueError, match="site"):
        config.site()
