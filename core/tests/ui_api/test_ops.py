"""Op dispatch without sockets: unknown ops, bad args, failures; the status data; what wakes a view and what it
sends."""

import asyncio
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.kernel.status import Status
from clark.protocol import ui
from clark.ui_api import ops, server, views


class Named(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


CALLER = ops.Caller("d1", "windows")


async def echo(db, args, caller):
    return {"name": args.name}


async def broken(db, args, caller):
    raise RuntimeError("boom")


def call(op: str, **args) -> ui.Call:
    return ui.Call(request=uuid.uuid4(), op=op, args=args)


async def test_dispatch(monkeypatch):
    monkeypatch.setattr(ops, "OPS", {"echo": ops.Op(Named, echo), "broken": ops.Op(Named, broken)})
    ok = await ops.run(None, call("echo", name="a"), CALLER)
    assert (ok.ok, ok.data) == (True, {"name": "a"})
    assert (await ops.run(None, call("nope"), CALLER)).message == "Unknown op nope."
    assert (await ops.run(None, call("echo", other=1), CALLER)).code == "invalid"
    failed = await ops.run(None, call("broken", name="a"), CALLER)
    assert (failed.code, failed.message) == ("failed", "broken failed.")  # never the exception's text


def test_not_found_and_a_bad_seal_key_read_alike_everywhere():
    e = ops.not_found("Device", "d9")
    assert (e.code, e.message) == ("not_found", "Device 'd9' does not exist.")
    try:
        ops.sealed_to("eA==", "secret")  # one byte: not a key
    except ops.OpError as bad:
        assert (bad.code, bad.message) == ("invalid", "Key is not an X25519 public key.")
    else:
        raise AssertionError("a bad key sealed")


class FakeWs:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


async def test_only_an_op_that_changes_something_wakes_the_views(monkeypatch):
    monkeypatch.setattr(ops, "OPS", {"read": ops.Op(Named, echo, wakes=False), "write": ops.Op(Named, echo)})
    api = server.Api(None)
    wake = asyncio.Event()
    api.wakes["tasks"].add(wake)
    await api._call(FakeWs(), call("read", name="a"), CALLER)
    assert not wake.is_set()
    await api._call(FakeWs(), call("write", name="a"), CALLER)
    assert wake.is_set()


async def test_a_view_is_sent_again_only_when_its_data_changed(monkeypatch):
    reads = iter([{"n": 1}, {"n": 1}, {"n": 1}, {"n": 2}])

    async def read(db, args):
        return next(reads, {"n": 2})

    monkeypatch.setattr(views, "VIEWS", {"v": views.ViewSpec((), read, every=0.01)})
    ws = FakeWs()
    task = asyncio.create_task(server.Api(None)._watch(ws, ui.Watch(request=uuid.uuid4(), view="v", args={})))
    async with asyncio.timeout(5):
        while len(ws.sent) < 2:
            await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert [ui.api_message.validate_json(s).data for s in ws.sent] == [{"n": 1}, {"n": 2}]


def test_a_heartbeat_write_does_not_wake_the_status_view():
    """`status` is read again on its interval; of its tables, `heartbeats` alone wakes nothing."""
    status = views.VIEWS["status"]
    assert "heartbeats" not in status.tables
    assert status.every == HEARTBEAT_SECONDS


def test_status_data_names_agents_and_marks_stalls():
    now = datetime(2026, 12, 19, 12, tzinfo=UTC)
    s = Status(
        now=now,
        emergency_stop=True,
        last_backup=None,
        processes=[("system", None)],
        agents={"a1": "core"},
        tasks=[{"id": "t1", "agent_id": "a1", "state": "running", "heartbeat_at": "2026-12-19T11:00:00+00:00"}],
        approvals=[{"id": "p1", "agent_id": "a1", "summary": "send mail"}],
        failing=[],
        core_errors=[{"body": "Gmail 503 on work@acme.com\nretrying"}],
        devices=[],
        stall_seconds=120,
    )
    data = views.status_data(s)
    assert data["emergency_stop"] is True
    assert data["tasks"] == [{"id": "t1", "agent": "core", "state": "running", "stalled": True}]
    assert data["approvals"] == [{"id": "p1", "agent": "core", "summary": "send mail"}]
    assert data["core_errors"] == ["Gmail 503 on work@acme.com"]
    assert data["processes"] == [{"name": "system", "at": None, "up": False}] and data["now"] == now.isoformat()


def test_every_watched_table_is_in_realtime():
    """One table outside the publication fails the whole watch channel: no view may name one."""
    import re
    from pathlib import Path

    from clark.ui_api import server  # noqa: F401 - registers every view

    sql = "\n".join(
        p.read_text(encoding="utf-8") for p in (Path(__file__).parents[3] / "supabase/migrations").glob("*.sql")
    )
    published = {
        m
        for line in sql.splitlines()
        if "supabase_realtime" in line and "ADD TABLE" in line.upper()
        for m in re.findall(r'\bpublic"?\."?(\w+)', line)
    }
    assert {t for v in views.VIEWS.values() for t in v.tables} <= published


async def test_a_page_reads_at_most_page_max_rows():
    for op, args in (
        ("sessions.page", {}),
        ("approvals.page", {}),
        ("transcript.page", {"session": "s"}),
        ("device.sessions", {}),
        ("audit.page", {}),
    ):
        out = await ops.run(None, call(op, limit=ops.PAGE_MAX + 1, **args), CALLER)
        assert out.code == "invalid", op


async def watched(monkeypatch, reads: list, frames: int, *, incremental=False) -> list:
    """The first `frames` messages of a view whose reads give `reads` in turn (an exception is raised), then the
    last."""
    left = list(reads)

    async def read(db, args):
        value = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(views, "VIEWS", {"v": views.ViewSpec((), read, every=0.01, incremental=incremental)})
    ws = FakeWs()
    task = asyncio.create_task(server.Api(None)._watch(ws, ui.Watch(request=uuid.uuid4(), view="v", args={})))
    try:
        async with asyncio.timeout(5):
            while len(ws.sent) < frames:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # nothing more comes
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return [ui.api_message.validate_json(s) for s in ws.sent]


async def test_a_view_that_fails_after_a_good_read_says_so_once_and_is_sent_again(monkeypatch):
    got = await watched(monkeypatch, [{"n": 1}, OSError("down"), OSError("down"), {"n": 1}], 3)
    assert [(v.data, bool(v.error)) for v in got] == [({"n": 1}, False), ({}, True), ({"n": 1}, False)]


async def test_a_feed_names_its_failure_and_what_is_gone(monkeypatch):
    def feed(*ids, whole=False):
        return {"items": [{"id": i, "at": i} for i in ids], "state": {}, "whole": whole}

    # "1" falls off a full page: not gone. "3" was deleted. Then the read fails and works again.
    got = await watched(
        monkeypatch,
        [feed("3", "2", "1"), feed("4", "3", "2"), feed("4", "2"), OSError("down"), feed("4", "2")],
        5,
        incremental=True,
    )
    assert [([i["id"] for i in f.items], f.removed, bool(f.error)) for f in got] == [
        (["3", "2", "1"], [], False),
        (["4"], [], False),
        ([], ["3"], False),
        ([], [], True),
        ([], [], False),
    ]


async def test_the_oldest_item_of_a_short_history_can_go_too(monkeypatch):
    short = [
        {"items": [{"id": "2", "at": "2"}, {"id": "1", "at": "1"}], "state": {}, "whole": True},
        {"items": [{"id": "2", "at": "2"}], "state": {}, "whole": True},
    ]
    assert (await watched(monkeypatch, short, 2, incremental=True))[1].removed == ["1"]


async def test_the_tools_an_approval_can_name():
    """Every built-in tool with a real name and the accepted MCP ones, none that cannot be listed."""

    class Db:
        async def select(self, table, **_):
            assert table == "mcp_servers"
            return [{"name": "notion", "tool_pins": {"create-page": {"description": "\nMakes a page.\nMore"}}}]

    tools = {t["name"]: t for t in (await ops.run(Db(), call("agent.tools"), CALLER)).data["tools"]}
    assert tools["gmail_send"]["effect"] and not tools["gmail_search"]["effect"]
    assert tools["mcp.notion.create-page"] | {"held": None} == {
        "name": "mcp.notion.create-page",
        "about": "Makes a page.",
        "effect": True,
        "held": None,
        "server": "notion",
    }
    assert not {"task_done", "task_failed", "tell_manager", "approval_decide"} & tools.keys()
