"""Core's call tools against a fake database whose rpcs behave like the SQL functions."""

from postgrest.exceptions import APIError

from clark.agent.tools import tools_for
from clark.agent.tools.call import call_tools


class FakeDb:
    def __init__(self, calls=(), refuse=None, ended="cancelled"):
        self.calls, self.refuse, self.ended, self.rpcs = list(calls), refuse, ended, []

    async def select(self, table, *, in_=None, **eq):
        return [c for c in self.calls if c["state"] in in_["state"]]

    async def rpc(self, name, **args):
        self.rpcs.append((name, args))
        if self.refuse:
            raise APIError({"message": self.refuse, "code": "P0001"})
        return "c1" if name == "call_start" else self.ended


class Ctx:
    def __init__(self, db):
        self.db = db


def named(db):
    return {t.name: t for t in call_tools(Ctx(db))}


def test_core_has_call_tools_others_do_not():
    both = {"call_start", "call_end"}
    assert both <= {t.name for t in tools_for({"permissions": {}, "human_channel": True}, Ctx(FakeDb()))}
    assert not both & {t.name for t in tools_for({"permissions": {}, "human_channel": False}, Ctx(FakeDb()))}


async def test_call_start_returns_id():
    db = FakeDb()
    out = await named(db)["call_start"].handler({"reason": "urgent"})
    assert "call c1" in out.text and "call_answered" in out.text and "call_declined" in out.text
    assert db.rpcs == [("call_start", {"p_reason": "urgent"})]


async def test_call_start_refusals_explain():
    for code, words in [
        ("call_live", "already live"),
        ("emergency_stop", "emergency stop"),
        ("conversation_open", "speak in the open conversation instead"),
    ]:
        out = await named(FakeDb(refuse=code))["call_start"].handler({"reason": "x"})
        assert not out.ok and out.code == code and words in out.text


async def test_call_end_without_id_takes_live_call():
    db = FakeDb([{"id": "c1", "state": "connected"}], ended="ending")
    assert (await named(db)["call_end"].handler({})).text == "Ending after your sentence."
    assert db.rpcs == [("call_end_request", {"p_call": "c1"})]
    assert (
        await named(FakeDb([{"id": "c1", "state": "ringing"}]))["call_end"].handler({})
    ).text == "Cancelled the ringing call."


async def test_call_end_when_none():
    db = FakeDb()
    assert (await named(db)["call_end"].handler({})).text == "No call is live."
    assert (await named(db)["call_end"].handler({"call_id": "c9"})).text == "That call already ended."
    assert not db.rpcs
