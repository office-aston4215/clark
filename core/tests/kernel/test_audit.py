import logging
from uuid import uuid4

import httpx
import pytest

from clark.common.config import Config
from clark.kernel.audit import audit
from clark.kernel.db import Db


class FakeDb:
    def __init__(self, error: Exception | None = None):
        self.calls, self.error = [], error

    async def rpc(self, name, **args):
        self.calls.append((name, args))
        if self.error:
            raise self.error


async def test_audit_calls_rpc():
    db = FakeDb()
    await audit(db, "x.test", "t", {"a": 1})
    assert db.calls == [
        ("audit_write", {"p_action": "x.test", "p_target": "t", "p_details": {"a": 1}, "p_actor": None})
    ]


async def test_audit_never_raises(caplog):
    with caplog.at_level(logging.ERROR):
        assert await audit(FakeDb(httpx.ConnectError("down")), "x.test") is None
    assert "audit x.test failed" in caplog.text


@pytest.mark.db
async def test_connect_sends_actor_header(db):
    target = uuid4().hex  # audit_log is append-only: a rerun must not see the last run's row
    d = await Db.connect(Config.load(), actor="test")
    try:
        await audit(d, "x.header_test", target)
        rows = await d.select("audit_log", target=target)
        assert [r["actor"] for r in rows] == ["test"]
    finally:
        await d.client.remove_all_channels()


async def test_credential_use_audited(monkeypatch):
    from clark.agent import device_loop
    from clark.common import credentials
    from clark.protocol.contracts import Node

    secret = "s3cret-pw"
    stored = {"cred.bank": credentials.dump(credentials.Entry("alice", secret, None))}
    monkeypatch.setattr(credentials.keyring, "get_password", lambda svc, name: stored.get(name))
    nodes = [
        Node(
            i=3,
            parent=0,
            role="edit",
            name="Password",
            value=None,
            states=[],
            rect=(0, 0, 10, 10),
            rid=None,
            actions=["set_text"],
        )
    ]
    db = FakeDb()
    action = await device_loop._action(
        {"op": "set_text", "target": 3, "credential": "bank", "part": "password"},
        nodes,
        {"bank": {"apps": ["bank.exe"], "sites": []}},
        db,
    )
    assert action.typed.value == secret
    assert db.calls == [
        ("audit_write", {"p_action": "credential.use", "p_target": "bank", "p_details": {}, "p_actor": None})
    ]
    assert secret not in repr(db.calls)
