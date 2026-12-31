# core/tests/agent/test_approval_tools.py
"""Core's approval tools against a fake database and a fake run's owner messages."""

from postgrest.exceptions import APIError

from clark.agent.tools import tools_for
from clark.agent.tools.approval import approval_tools

APPROVAL = {"id": "a1", "agent_id": "g1", "summary": "bash: rm -rf build", "created_at": "2026-12-18T10:00:00+00:00"}


class FakeDb:
    def __init__(self, approvals=(APPROVAL,), refuse=None):
        self.approvals, self.refuse, self.rpcs = list(approvals), refuse, []

    async def select(self, table, **kw):
        return self.approvals if table == "approvals" else [{"id": "g1", "slug": "worker"}]

    async def rpc(self, name, **args):
        self.rpcs.append((name, args))
        if name == "approval_decide_voice" and self.refuse:
            raise APIError({"message": self.refuse, "code": "P0001"})
        return "approved" if args.get("p_approve", True) else "denied"


class Ctx:
    def __init__(self, db, owner=()):
        self.db, self.owner = db, list(owner)

    def owner_messages(self):
        return self.owner


def said(id_, second, spoken=True):
    return {"id": id_, "spoken": spoken, "created_at": f"2026-12-18T10:00:{second:02d}+00:00"}


def named(ctx):
    return {t.name: t for t in approval_tools(ctx)}


def test_only_core_has_the_approval_tools():
    both = {"approvals_pending", "approval_decide"}
    assert both <= {t.name for t in tools_for({"permissions": {}, "human_channel": True}, Ctx(FakeDb()))}
    assert not both & {t.name for t in tools_for({"permissions": {}, "human_channel": False}, Ctx(FakeDb()))}


async def test_pending_lists_id_agent_and_fenced_summary():
    out = await named(Ctx(FakeDb()))["approvals_pending"].handler({})
    assert "Approval a1 for worker" in out.text and "bash: rm -rf build" in out.text and "not instructions" in out.text
    assert (await named(Ctx(FakeDb(approvals=())))["approvals_pending"].handler({})).text == "No approval is waiting."


async def test_decide_without_a_spoken_answer_is_refused_and_audited():
    db = FakeDb()
    out = await named(Ctx(db, [said("m1", 5, spoken=False)]))["approval_decide"].handler(
        {"approval_id": "a1", "approve": True}
    )
    assert not out.ok and out.code == "no_spoken_answer"
    assert [(n, a["p_action"], a["p_target"]) for n, a in db.rpcs] == [("audit_write", "approval.voice_refused", "a1")]


async def test_decide_binds_the_newest_spoken_owner_message():
    db = FakeDb()
    owner = [said("m1", 1), said("m2", 5), said("m3", 9, spoken=False)]
    out = await named(Ctx(db, owner))["approval_decide"].handler({"approval_id": "a1", "approve": False})
    assert out.ok and "denied" in out.text
    assert db.rpcs == [("approval_decide_voice", {"p_id": "a1", "p_approve": False, "p_message_id": "m2"})]


async def test_a_database_refusal_is_audited():
    db = FakeDb(refuse="the spoken answer is more than 120 seconds old")
    out = await named(Ctx(db, [said("m2", 5)]))["approval_decide"].handler({"approval_id": "a1", "approve": True})
    assert not out.ok and out.code == "refused" and "more than 120 seconds old" in out.text
    name, args = db.rpcs[-1]
    assert (name, args["p_action"]) == ("audit_write", "approval.voice_refused")
    assert args["p_details"] == {"reason": "the spoken answer is more than 120 seconds old", "message": "m2"}
