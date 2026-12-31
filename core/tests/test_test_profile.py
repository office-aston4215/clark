import json

import pytest

from clark.common.config import Config


def test_no_profile_never_falls_back_to_installed_config(monkeypatch):
    monkeypatch.delenv("CLARK_TEST_PROFILE", raising=False)
    with pytest.raises(ValueError, match="isolated test profile"):
        Config.load_test()


@pytest.mark.parametrize(
    "field,value",
    [
        ("api_url", "http://127.0.0.1:56321"),
        ("db_url", "postgresql://postgres:test@127.0.0.1:56322/postgres"),
        ("api_url", "https://example.com:56431"),
    ],
)
def test_profile_rejects_installed_or_remote_targets(monkeypatch, field, value):
    profile = {
        "mode": "local",
        "api_url": "http://127.0.0.1:56431",
        "db_url": "postgresql://postgres:test@127.0.0.1:56432/postgres",
        "service_key": "test",
        "auth_url": "http://127.0.0.1:56431/auth/v1",
    }
    profile[field] = value
    monkeypatch.setenv("CLARK_TEST_PROFILE", json.dumps(profile))
    with pytest.raises(ValueError, match="isolated test profile"):
        Config.load_test()


def test_subprocess_config_uses_validated_test_profile(monkeypatch):
    profile = {
        "mode": "local",
        "api_url": "http://127.0.0.1:56431",
        "db_url": "postgresql://postgres:test@127.0.0.1:56432/postgres",
        "service_key": "test",
        "auth_url": "http://127.0.0.1:56431/auth/v1",
    }
    monkeypatch.setenv("CLARK_TEST_PROFILE", json.dumps(profile))
    assert Config.load() == Config(**profile)


async def test_installed_services_are_unreachable_from_tests():
    import asyncio

    from clark.common import testing

    with pytest.raises(ConnectionRefusedError, match="installed Clark"):
        await asyncio.open_connection("127.0.0.1", 56331)  # the installed `voice`
    assert testing._refused == ["127.0.0.1:56331"]
    testing._refused.clear()  # expected here: the fixture's teardown would fail the test otherwise
