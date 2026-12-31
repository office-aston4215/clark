import pytest

from clark.kernel import permissions


def test_valid_permissions_pass():
    value = {"bash": True, "google_accounts": ["a@example.com"]}
    assert permissions.validate(value) == value
    assert permissions.validate({}) == {}


def test_string_false_is_refused():
    with pytest.raises(permissions.PermissionsError, match=r"permissions\.bash must be true or false"):
        permissions.validate({"bash": "false"})


def test_unknown_key_is_refused():
    with pytest.raises(permissions.PermissionsError, match=r"permissions\.shell"):
        permissions.validate({"shell": True})


@pytest.mark.parametrize("value", ["a@example.com", [1], None])
def test_google_accounts_must_be_a_list_of_strings(value):
    with pytest.raises(permissions.PermissionsError, match=r"permissions\.google_accounts"):
        permissions.validate({"google_accounts": value})


def test_not_an_object_is_refused():
    with pytest.raises(permissions.PermissionsError, match="JSON object"):
        permissions.validate(["bash"])


@pytest.mark.parametrize("value", ["all", True, None, ["read"]])
def test_memory_key_validated(value):
    with pytest.raises(permissions.PermissionsError, match=r"^permissions\.memory must be none, read or write\.$"):
        permissions.validate({"memory": value})
    for level in ("none", "read", "write"):
        assert permissions.validate({"memory": level}) == {"memory": level}


def test_memory_level():
    assert [
        permissions.memory_level(row)
        for row in (
            {},
            {"permissions": None},
            {"permissions": {"memory": "read"}},
            {"permissions": {"memory": "write"}},
            {"permissions": {"memory": "none"}},
            {"permissions": {"memory": ["write"]}},
        )
    ] == ["write", "write", "read", "write", None, None]


@pytest.mark.parametrize("key", ["devices", "credentials"])
@pytest.mark.parametrize("value", ["laptop", [1], None, True])
def test_devices_permission_must_be_a_list_of_strings(key, value):
    with pytest.raises(permissions.PermissionsError, match=rf"permissions\.{key} must be a list of strings"):
        permissions.validate({key: value})
    assert permissions.validate({key: ["a"]}) == {key: ["a"]}


def test_allowed_devices_ignores_wrong_type():
    assert permissions.allowed_devices({"permissions": {"devices": ["a", 1]}}) == ["a"]
    assert permissions.allowed_devices({"permissions": {"devices": "a"}}) == []
    assert permissions.allowed_credentials({"permissions": {"credentials": ["k"]}}) == ["k"]
    assert permissions.allowed_credentials({"permissions": {"credentials": "k"}}) == []
    assert permissions.allowed_credentials({}) == []


def test_web_must_be_a_boolean():
    assert permissions.validate({"web": True}) == {"web": True}
    with pytest.raises(permissions.PermissionsError, match="permissions.web must be true or false"):
        permissions.validate({"web": "true"})


def test_web_allowed_only_for_exactly_true():
    assert permissions.web_allowed({"permissions": {"web": True}}) is True
    for value in ("true", 1, None, False):
        assert permissions.web_allowed({"permissions": {"web": value}}) is False
    assert permissions.web_allowed({}) is False


def test_health_allowed_only_for_exactly_true():
    assert permissions.validate({"health": True}) == {"health": True}
    with pytest.raises(permissions.PermissionsError, match="permissions.health must be true or false"):
        permissions.validate({"health": "true"})
    assert permissions.health_allowed({"permissions": {"health": True}}) is True
    for value in ("true", 1, None, False):
        assert permissions.health_allowed({"permissions": {"health": value}}) is False
    assert permissions.health_allowed({"permissions": None}) is False


def test_approval_cannot_list_approval_decide():
    with pytest.raises(permissions.PermissionsError, match=r"^permissions\.approval cannot list approval_decide"):
        permissions.validate({"approval": ["bash", "approval_decide"]})


def test_oversee_is_team_or_all():
    for level in ("team", "all"):
        assert permissions.validate({"oversee": level}) == {"oversee": level}
        assert permissions.oversight({"permissions": {"oversee": level}}) == level
    for wrong in ("none", True, ["team"], None):
        with pytest.raises(permissions.PermissionsError, match=r"^permissions\.oversee must be team or all\.$"):
            permissions.validate({"oversee": wrong})
        assert permissions.oversight({"permissions": {"oversee": wrong}}) is None
    assert permissions.oversight({"permissions": None}) is None


def test_core_cannot_grant_oversight():
    from clark.kernel.agents import AgentsError, within

    with pytest.raises(AgentsError, match=r"permissions\.oversee is not one Core may grant"):
        within({"oversee": "team", "memory": "none"}, {"permissions": {"oversee": "all"}})
