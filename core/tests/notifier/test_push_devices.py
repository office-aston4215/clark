"""Which devices a push goes to and by which way, with a fake database (test_notifier.py needs the stack)."""

import pytest

from clark.external import hub
from clark.kernel import google
from clark.notifier import fcm, state
from clark.notifier.state import Notifier

STATE = {
    "version": 1,
    "reports": {"count": 0, "high": 0, "through": None},
    "critical": [],
    "approvals": [],
    "core_down": False,
    "stop": False,
    "call": None,
}


class FakeDb:
    def __init__(self, account=None):
        self.account = account
        self.updates = []

    async def select(self, table, *, order=None, in_=None, **eq):
        rows = [{"platform": p, "id": p, "fcm_token": p} for p in ("android", "wear", "windows")]
        return [
            r for r in rows if all(r[k] in v for k, v in (in_ or {}).items()) and all(r[k] == v for k, v in eq.items())
        ]

    async def setting(self, key):
        assert key == "fcm"
        return {"account": self.account, "project": "proj"}

    async def update(self, table, values, **eq):
        self.updates.append((table, values, eq))


@pytest.fixture
def ways(monkeypatch):
    """What went to Google and what to the hub, the stored push key, and the errors Core was told."""
    ways = {"google": [], "hub": [], "key": None, "told": [], "fails": None}

    async def send(api, project, token, data, priority):
        ways["google"].append((api, project, token, priority))

    async def push(key, token, data, priority):
        ways["hub"].append((key, token, priority))
        if ways["fails"]:
            raise ways["fails"]

    async def core_error(db, text):
        ways["told"].append(text)

    monkeypatch.setattr(fcm, "send", send)
    monkeypatch.setattr(hub, "push", push)
    monkeypatch.setattr(google, "api_for", lambda email: email)
    monkeypatch.setattr(state.keyring, "get_password", lambda service, name: ways["key"])
    monkeypatch.setattr(state.proc, "core_error", core_error)
    return ways


async def test_the_watch_gets_its_own_push(ways):
    ways["key"] = "k"
    await Notifier(FakeDb()).push(STATE)
    assert [token for _, token, _ in ways["hub"]] == ["android", "wear"]


async def test_an_account_set_for_fcm_wins_over_the_push_key(ways):
    ways["key"] = "k"
    await Notifier(FakeDb(account="core@example.com")).push(STATE)
    assert ways["google"] == [("core@example.com", "proj", t, "normal") for t in ("android", "wear")]
    assert ways["hub"] == []


async def test_without_an_account_the_hub_carries_the_push(ways):
    ways["key"] = "k"
    await Notifier(FakeDb()).push(STATE | {"stop": True})
    assert ways["hub"] == [("k", "android", "high"), ("k", "wear", "high")] and ways["google"] == []


async def test_a_token_the_hub_calls_unregistered_is_forgotten(ways):
    ways |= {"key": "k", "fails": hub.HubError("UNREGISTERED", 410)}
    db = FakeDb()
    await Notifier(db).push(STATE)
    assert db.updates == [("devices", {"fcm_token": None}, {"id": t, "fcm_token": t}) for t in ("android", "wear")]
    assert ways["told"] == []


async def test_a_failing_hub_is_reported_without_naming_google(ways):
    ways |= {"key": "k-secret", "fails": hub.HubError("fcm", 502)}
    await Notifier(FakeDb()).push(STATE)
    (text,) = ways["told"]
    assert "fcm" in text and "Google" not in text and "k-secret" not in text


async def test_with_neither_the_problem_is_reported_once(ways):
    notifier = Notifier(FakeDb())
    await notifier.push(STATE)
    await notifier.push(STATE)
    (text,) = ways["told"]
    assert "Connections page" in text
