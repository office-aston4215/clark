"""CodexProvider against an in-memory app-server: the JSON-RPC traffic of `codex app-server` (protocol v2 at
rust-v0.179.0), scripted per test."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clark.kernel.tool_result import ToolResult
from clark.kernel.toolspec import ToolSpec
from clark.providers import codex
from clark.providers.base import (
    ContextFull,
    LimitError,
    TextDelta,
    ThinkingDelta,
    TransientError,
    TurnEnd,
    Usage,
)
from clark.providers.codex import DEVELOPER, CodexProvider, Rpc, RpcError


class FakeServer:
    """The transport's other end. `inbox` holds what the client sent; the test pushes what the server sends."""

    def __init__(self):
        self.inbox: asyncio.Queue[dict] = asyncio.Queue()
        self.outbox: asyncio.Queue[dict | None] = asyncio.Queue()
        self.closed = False

    # Transport, as the client sees it
    async def send(self, msg: dict) -> None:
        await self.inbox.put(msg)

    async def recv(self) -> dict:
        msg = await self.outbox.get()
        if msg is None:
            raise TransientError("codex: app-server closed its output")
        return msg

    async def close(self) -> None:
        self.closed = True

    # the server side
    async def sent(self, method: str) -> dict:
        """The next message the client sent, which must be `method`."""
        msg = await asyncio.wait_for(self.inbox.get(), 2)
        assert msg.get("method") == method, msg
        return msg

    def reply(self, request: dict, result: dict) -> None:
        self.outbox.put_nowait({"id": request["id"], "result": result})

    def push(self, method: str, params: dict, id: int | None = None) -> None:
        self.outbox.put_nowait({"method": method, "params": params, **({"id": id} if id is not None else {})})


async def test_rpc_matches_responses_and_keeps_inbound_order():
    server = FakeServer()
    rpc = Rpc(server)
    call = asyncio.create_task(rpc.request("thread/start", {"model": "m"}))
    request = await server.sent("thread/start")
    server.push("item/agentMessage/delta", {"delta": "a"})
    server.push("item/tool/call", {"callId": "c1", "tool": "echo", "arguments": {}}, id=900)
    server.reply(request, {"thread": {"id": "t1"}})
    assert await call == {"thread": {"id": "t1"}}
    assert (await rpc.next())["method"] == "item/agentMessage/delta"
    assert (await rpc.next())["id"] == 900  # a server request comes in order with the notifications
    await rpc.answer(900, {"success": True, "contentItems": []})
    assert await server.inbox.get() == {"id": 900, "result": {"success": True, "contentItems": []}}
    await rpc.close()


async def test_rpc_error_and_a_closed_server_reach_the_caller():
    server = FakeServer()
    rpc = Rpc(server)
    call = asyncio.create_task(rpc.request("turn/start", {}))
    request = await server.sent("turn/start")
    server.outbox.put_nowait({"id": request["id"], "error": {"code": -32600, "message": "no thread"}})
    with pytest.raises(RpcError, match="no thread"):
        await call
    pending = asyncio.create_task(rpc.request("turn/start", {}))
    await server.sent("turn/start")
    server.outbox.put_nowait(None)  # the process died
    with pytest.raises(TransientError):
        await pending
    with pytest.raises(TransientError):
        await rpc.next()
    await rpc.close()
    assert server.closed


async def test_close_releases_a_waiting_request_and_next_and_later_requests_fail_at_once():
    server = FakeServer()
    rpc = Rpc(server)
    call = asyncio.create_task(rpc.request("turn/start", {}))
    await server.sent("turn/start")
    waiting = asyncio.create_task(rpc.next())
    await asyncio.sleep(0)
    await rpc.close()
    with pytest.raises(TransientError):
        await asyncio.wait_for(call, 2)
    with pytest.raises(TransientError):
        await asyncio.wait_for(waiting, 2)
    with pytest.raises(TransientError):  # the stream is over: nothing waits for an answer
        await asyncio.wait_for(rpc.request("turn/start", {}), 2)


def test_codex_env_scrubs_inherited_names_and_keeps_path_clean(monkeypatch, tmp_path):
    from clark.kernel.keys import codex_env

    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "RUST_LOG"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("PATH", "")
    env = codex_env(tmp_path)
    assert env["CODEX_HOME"] == str(tmp_path)
    assert not {k for k in env if k.startswith(("OPENAI_", "CODEX_"))} - {"CODEX_HOME"}
    assert "RUST_LOG" not in env  # a trace level could write the apiKey request to app-server.log
    assert "" not in env["PATH"].split(__import__("os").pathsep)


class FakeProcess:
    """The app-server child as AppServer sees it; `exits_on_eof` is whether closing its input ends it."""

    def __init__(self, seen: list, exits_on_eof: bool):
        self.seen, self.exits_on_eof, self.returncode = seen, exits_on_eof, None
        self._exited = asyncio.Event()
        self.stdin = self

    def close(self) -> None:  # its stdin
        self.seen.append("stdin closed")
        if self.exits_on_eof:
            self._exit()

    def kill(self) -> None:
        self.seen.append("kill")
        self._exit()

    def _exit(self) -> None:
        self.returncode = 0
        self._exited.set()

    async def wait(self) -> int:
        await self._exited.wait()
        return 0


class FakeJob:
    def __init__(self, seen: list):
        self.seen = seen

    def Close(self) -> None:  # pywin32's name
        self.seen.append("job closed")


@pytest.mark.parametrize(
    ("exits_on_eof", "order"),
    [
        (True, ["stdin closed", "job closed"]),
        (False, ["stdin closed", "kill", "job closed"]),
    ],
)
async def test_closing_the_app_server_ends_its_input_then_kills_then_ends_what_it_started(
    monkeypatch, exits_on_eof, order
):
    from clark.providers import codex

    monkeypatch.setattr(codex, "CLOSE_SECONDS", 0.05)
    seen: list = []
    server = codex.AppServer(FakeProcess(seen, exits_on_eof), FakeJob(seen))  # pyright: ignore[reportArgumentType]
    await asyncio.wait_for(server.close(), 2)
    assert seen == order  # the job ends the commands unified exec left running (D-Z)
    await server.close()
    assert seen == order  # once


async def test_a_close_cancelled_while_it_waits_still_kills_and_ends_the_job(monkeypatch):
    from clark.providers import codex

    monkeypatch.setattr(codex, "CLOSE_SECONDS", 5)
    seen: list = []
    server = codex.AppServer(FakeProcess(seen, exits_on_eof=False), FakeJob(seen))  # pyright: ignore[reportArgumentType]
    closing = asyncio.create_task(server.close())
    await asyncio.sleep(0.05)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert seen == ["stdin closed", "kill", "job closed"]


async def test_a_kill_that_fails_after_a_cancel_still_ends_the_job(monkeypatch):
    from clark.providers import codex

    class Gone(FakeProcess):
        def kill(self) -> None:  # it exited between the cancel and the kill
            raise ProcessLookupError

    monkeypatch.setattr(codex, "CLOSE_SECONDS", 5)
    seen: list = []
    server = codex.AppServer(Gone(seen, exits_on_eof=False), FakeJob(seen))  # pyright: ignore[reportArgumentType]
    closing = asyncio.create_task(server.close())
    await asyncio.sleep(0.05)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert seen == ["stdin closed", "job closed"]


class Recorder:
    """ToolEvents that keeps what it was told, in order."""

    def __init__(self):
        self.log: list[tuple] = []
        self.beats = 0

    def progress(self) -> None:
        self.beats += 1

    async def started(self, call_id, name, args):
        self.log.append(("started", call_id, name, args))

    async def finished(self, call_id, name, result):
        self.log.append(("finished", call_id, result.text))

    async def usage(self, provider, model, usage):
        self.log.append(("usage", provider, model, usage))


def signed_in(tmp_path: Path, mtime: int = 1_000) -> Path:
    """A key folder after key.add's sign-in: Codex's auth.json and Clark's stamp (`clark-signed-in`)."""
    (tmp_path / "auth.json").write_text("{}", encoding="utf-8")
    stamp = tmp_path / "clark-signed-in"
    stamp.write_text("", encoding="utf-8")
    os.utime(stamp, (mtime, mtime))
    return tmp_path


async def echo(args: dict) -> ToolResult:
    return ToolResult(f"echo {args['x']}")


ECHO = ToolSpec("echo", "Echo x.", {"type": "object", "properties": {"x": {"type": "integer"}}}, echo, effect=False)


async def opened(server: FakeServer) -> dict:
    """Plays the server's side of a new session; returns the thread/start params."""
    init = await server.sent("initialize")
    assert init["params"]["capabilities"] == {"experimentalApi": True}
    server.reply(init, {})
    await server.sent("initialized")
    start = await server.sent("thread/start")
    server.reply(start, {"thread": {"id": "t1"}})
    return start["params"]


async def collect(provider, transcript, tools, events) -> list:
    return [d async for d in provider.stream("You are Clark.", transcript, tools, events)]


async def test_a_turn_streams_text_and_thinking_and_runs_clark_tools(tmp_path):
    server, events = FakeServer(), Recorder()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    transcript = [{"role": "user", "content": {"text": "hi"}}]
    turn = asyncio.create_task(collect(provider, transcript, [ECHO], events))
    params = await opened(server)
    assert params["baseInstructions"] == "You are Clark." and params["developerInstructions"] == DEVELOPER
    assert params["config"]["features.shell_tool"] is False
    assert params["cwd"] == str(tmp_path) and params["model"] == "gpt-5.5"
    assert params["dynamicTools"] == [
        {"type": "function", "name": "echo", "description": "Echo x.", "inputSchema": ECHO.schema}
    ]
    start = await server.sent("turn/start")
    assert start["params"]["threadId"] == "t1" and "hi" in start["params"]["input"][0]["text"]
    server.reply(start, {"turn": {"id": "u1"}})
    server.push("item/reasoning/summaryTextDelta", {"delta": "plan"})
    server.push("item/agentMessage/delta", {"delta": "looking"})
    server.push(
        "item/tool/call",
        {"threadId": "t1", "turnId": "u1", "callId": "c1", "tool": "echo", "arguments": {"x": 1}},
        id=7,
    )
    answer = await asyncio.wait_for(server.inbox.get(), 2)
    assert answer == {"id": 7, "result": {"contentItems": [{"type": "inputText", "text": "echo 1"}], "success": True}}
    last = {
        "inputTokens": 100,
        "cachedInputTokens": 60,
        "cacheWriteInputTokens": 0,
        "outputTokens": 5,
        "reasoningOutputTokens": 2,
        "totalTokens": 105,
    }
    server.push(
        "thread/tokenUsage/updated", {"threadId": "t1", "turnId": "u1", "tokenUsage": {"last": last, "total": last}}
    )
    server.push("item/agentMessage/delta", {"delta": " done"})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    deltas = await asyncio.wait_for(turn, 2)
    assert deltas == [ThinkingDelta("plan"), TextDelta("looking"), TextDelta(" done"), TurnEnd()]
    assert events.log == [
        ("started", "c1", "echo", {"x": 1}),
        ("finished", "c1", "echo 1"),
        ("usage", "openai", "gpt-5.5", Usage(40, 5, 60, 0)),
    ]
    assert events.beats >= 6

    # the next turn sends only its new input, on the same thread
    transcript += [
        {"role": "assistant", "content": {"text": "looking done"}},
        {"role": "user", "content": {"text": "again"}},
    ]
    second = asyncio.create_task(collect(provider, transcript, [ECHO], events))
    start = await server.sent("turn/start")
    assert "again" in start["params"]["input"][0]["text"] and "looking done" not in start["params"]["input"][0]["text"]
    server.reply(start, {"turn": {"id": "u2"}})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u2", "status": "completed"}})
    assert await asyncio.wait_for(second, 2) == [TurnEnd()]
    await provider.aclose()
    assert server.closed


async def test_mcp_tools_go_under_a_name_codex_does_not_reserve_and_come_back_as_clark_s(tmp_path):
    """Codex refuses dynamic tools named `mcp` or `mcp__*` at thread/start (`dynamic tool name is reserved`)."""
    server, events = FakeServer(), Recorder()
    kakao = ToolSpec("mcp__kakaotalk__status", "Status.", ECHO.schema, echo, effect=False)
    bare = ToolSpec("mcp", "Bare.", ECHO.schema, echo, effect=False)

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(
        collect(provider, [{"role": "user", "content": {"text": "hi"}}], [ECHO, kakao, bare], events)
    )
    params = await opened(server)
    names = [t["name"] for t in params["dynamicTools"]]
    assert names == ["echo", "clark_mcp__kakaotalk__status", "clark_mcp"]
    assert not any(n == "mcp" or n.startswith("mcp__") for n in names)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    server.push("item/tool/call", {"callId": "c1", "tool": "clark_mcp__kakaotalk__status", "arguments": {"x": 2}}, id=7)
    assert (await asyncio.wait_for(server.inbox.get(), 2))["result"]["contentItems"][0]["text"] == "echo 2"
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    assert events.log[0] == ("started", "c1", "mcp__kakaotalk__status", {"x": 2})  # the ledger keeps Clark's name
    await provider.aclose()


async def test_a_screenshot_goes_as_an_image_input(tmp_path):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    shot = {"text": "look", "image": {"media_type": "image/png", "data": b"\x89PNG"}}
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": shot}], [], Recorder()))
    await opened(server)
    start = await server.sent("turn/start")
    assert start["params"]["input"][1] == {"type": "image", "url": "data:image/png;base64,iVBORw=="}
    server.reply(start, {"turn": {"id": "u1"}})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    await provider.aclose()


async def test_a_key_that_is_not_signed_in_is_skipped_not_broken(tmp_path):
    provider = CodexProvider("gpt-5.5", tmp_path, str(tmp_path), spawn=None)
    with pytest.raises(LimitError) as e:
        await collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder())
    assert e.value.auth and not e.value.broken


async def test_an_api_key_signs_in_from_the_keyring_and_is_resent_when_replaced(tmp_path, monkeypatch):
    from clark.providers import base

    stored = {"key.k2": "sk-1"}
    monkeypatch.setattr(base, "secret", stored.get)
    servers = [FakeServer(), FakeServer()]
    spawned = iter(servers)

    async def spawn():
        return next(spawned)

    provider = CodexProvider("gpt-5.5", tmp_path, str(tmp_path), "key.k2", spawn=spawn)  # no auth.json

    async def one_turn(server: FakeServer, key: str) -> None:
        turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
        init = await server.sent("initialize")
        server.reply(init, {})
        await server.sent("initialized")
        login = await server.sent("account/login/start")
        assert login["params"] == {"type": "apiKey", "apiKey": key}
        server.reply(login, {"type": "apiKey"})
        server.reply(await server.sent("thread/start"), {"thread": {"id": "t1"}})
        server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
        server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
        await asyncio.wait_for(turn, 2)

    await one_turn(servers[0], "sk-1")
    stored["key.k2"] = "sk-2"  # another value
    await one_turn(servers[1], "sk-2")
    await provider.aclose()


async def test_an_api_key_with_no_stored_value_is_skipped_not_broken(tmp_path, monkeypatch):
    from clark.providers import base

    monkeypatch.setattr(base, "secret", lambda name: None)
    provider = CodexProvider("gpt-5.5", tmp_path, str(tmp_path), "key.k2", spawn=None)
    with pytest.raises(LimitError) as e:
        await collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder())
    assert e.value.auth and not e.value.broken


RESETS = 1_900_000_000


@pytest.mark.parametrize(
    ("info", "kind", "check"),
    [
        ("usageLimitExceeded", LimitError, lambda e: e.reset_at == datetime.fromtimestamp(RESETS, UTC) and not e.auth),
        ("rateLimitExceeded", LimitError, lambda e: not e.auth),
        *[
            (spent, LimitError, lambda e: e.reset_at is None and not e.auth and not e.broken)
            for spent in (
                "apiKeySpendLimitExceeded",
                "projectSpendLimitExceeded",
                "organizationSpendLimitExceeded",
                "gatewaySpendLimitExceeded",
                "sessionBudgetExceeded",
            )
        ],  # no window says when: no reset time
        ("flexUnavailable", TransientError, lambda e: True),
        ("policyCapacityUnavailable", TransientError, lambda e: True),
        ("unauthorized", LimitError, lambda e: e.broken),
        ("contextWindowExceeded", ContextFull, lambda e: True),
        ("serverOverloaded", TransientError, lambda e: True),
        ({"responseStreamDisconnected": {"httpStatusCode": None}}, TransientError, lambda e: True),
        ("badRequest", RuntimeError, lambda e: "badRequest" in str(e)),
    ],
)
async def test_a_failed_turn_maps_to_the_chain_errors(tmp_path, info, kind, check):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    window = {"usedPercent": 100, "resetsAt": RESETS, "windowDurationMins": 300}
    server.push("account/rateLimits/updated", {"rateLimits": {"primary": window, "secondary": None}})
    error = {"message": "no", "codexErrorInfo": info}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "failed", "error": error}})
    with pytest.raises(kind) as e:
        await asyncio.wait_for(turn, 2)
    assert check(e.value)
    assert server.closed  # every failed turn drops the session
    assert provider.windows == {
        "five_hour": {"percent": 100, "resets_at": datetime.fromtimestamp(RESETS, UTC).isoformat()}
    }


@pytest.mark.parametrize("other", [{"usedPercent": 10, "resetsAt": 1}, "x", {"usedPercent": "x"}])
async def test_a_usage_limit_without_a_pushed_window_reads_the_limits(tmp_path, other):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    error = {"message": "limit", "codexErrorInfo": "usageLimitExceeded"}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "failed", "error": error}})
    read = await server.sent("account/rateLimits/read")
    window = {"usedPercent": 100, "resetsAt": RESETS, "windowDurationMins": 10080}
    server.reply(read, {"rateLimits": {"primary": other, "secondary": window}})
    with pytest.raises(LimitError) as e:
        await asyncio.wait_for(turn, 2)
    assert e.value.reset_at == datetime.fromtimestamp(RESETS, UTC)
    assert provider.windows == {"week": {"percent": 100, "resets_at": datetime.fromtimestamp(RESETS, UTC).isoformat()}}


async def test_a_dead_server_is_transient(tmp_path):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    server.outbox.put_nowait(None)
    with pytest.raises(TransientError):
        await asyncio.wait_for(turn, 2)


async def test_a_token_refresh_keeps_the_session_and_a_new_sign_in_replaces_it(tmp_path):
    servers = [FakeServer(), FakeServer()]
    spawned = iter(servers)

    async def spawn():
        return next(spawned)

    home = signed_in(tmp_path)
    provider = CodexProvider("gpt-5.5", home, str(tmp_path), spawn=spawn)
    transcript = [{"role": "user", "content": {"text": "hi"}}]

    async def one_turn(server: FakeServer, opening: bool, turn_id: str) -> None:
        turn = asyncio.create_task(collect(provider, transcript, [], Recorder()))
        if opening:
            await opened(server)
        server.reply(await server.sent("turn/start"), {"turn": {"id": turn_id}})
        server.push("turn/completed", {"threadId": "t1", "turn": {"id": turn_id, "status": "completed"}})
        await asyncio.wait_for(turn, 2)

    await one_turn(servers[0], True, "u1")
    (home / "auth.json").write_text('{"refreshed": 1}', encoding="utf-8")  # Codex's own token refresh
    os.utime(home / "auth.json", (5_000, 5_000))
    await one_turn(servers[0], False, "u2")  # same session
    assert not servers[0].closed
    signed_in(home, mtime=9_000)  # key.replace: a new sign-in
    await one_turn(servers[1], True, "u3")
    assert servers[0].closed
    await provider.aclose()


async def test_a_removed_api_key_closes_the_running_session(tmp_path, monkeypatch):
    from clark.providers import base

    stored = {"key.k2": "sk-1"}
    monkeypatch.setattr(base, "secret", stored.get)
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", tmp_path, str(tmp_path), "key.k2", spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    server.reply(await server.sent("initialize"), {})
    await server.sent("initialized")
    server.reply(await server.sent("account/login/start"), {})
    server.reply(await server.sent("thread/start"), {"thread": {"id": "t1"}})
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    del stored["key.k2"]  # removed from the keyring mid-session
    with pytest.raises(LimitError):
        await collect(provider, [{"role": "user", "content": {"text": "again"}}], [], Recorder())
    assert server.closed  # the old app-server does not keep the old key in memory


async def test_a_thread_start_without_an_id_closes_the_connection(tmp_path):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    server.reply(await server.sent("initialize"), {})
    await server.sent("initialized")
    server.reply(await server.sent("thread/start"), {"thread": {}})
    with pytest.raises(KeyError):
        await asyncio.wait_for(turn, 2)
    assert server.closed


async def started(events: Recorder, call_id: str, name: str, args: dict | None = None) -> None:
    async def seen() -> None:
        while ("started", call_id, name, args or {}) not in events.log:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(seen(), 2)


async def test_a_lost_lease_during_the_live_turn_ends_it_and_closes_the_session(tmp_path):
    from clark.kernel.execution import LeaseLost

    server, events = FakeServer(), Recorder()
    gate = asyncio.Event()

    async def late(args: dict) -> ToolResult:
        await gate.wait()
        return ToolResult("late")

    late_tool = ToolSpec("late", "Waits.", {"type": "object"}, late, effect=False)

    async def finished(call_id, name, result):
        raise LeaseLost

    events.finished = finished

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [late_tool], events))
    await opened(server)
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
    server.push("item/tool/call", {"callId": "c1", "tool": "late", "arguments": {}}, id=7)
    await started(events, "c1", "late")
    gate.set()  # the turn is still in flight when the tool fails
    with pytest.raises(LeaseLost):
        await asyncio.wait_for(turn, 2)
    assert server.closed


async def test_a_cut_turn_is_interrupted_and_drained_before_the_next(tmp_path):
    server, events = FakeServer(), Recorder()
    gate = asyncio.Event()

    async def slow(args: dict) -> ToolResult:
        await gate.wait()
        return ToolResult("never")

    slow_tool = ToolSpec("slow", "Waits.", {"type": "object"}, slow, effect=False)

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    transcript = [{"role": "user", "content": {"text": "hi"}}]
    turn = asyncio.create_task(collect(provider, transcript, [slow_tool], events))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    server.push("item/tool/call", {"callId": "c1", "tool": "slow", "arguments": {}}, id=7)
    await started(events, "c1", "slow")
    turn.cancel()
    interrupt = await server.sent("turn/interrupt")
    assert interrupt["params"] == {"threadId": "t1", "turnId": "u1"}
    server.reply(interrupt, {})
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert not server.closed  # the session stays for the next turn

    # the cut turn's tail is read away first; nothing of it reaches the next turn
    server.push("item/agentMessage/delta", {"delta": "stale"})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "interrupted"}})
    transcript.append({"role": "user", "content": {"text": "next"}})
    second = asyncio.create_task(collect(provider, transcript, [slow_tool], events))
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u2"}})
    server.push("item/agentMessage/delta", {"delta": "fresh"})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u2", "status": "completed"}})
    assert await asyncio.wait_for(second, 2) == [TextDelta("fresh"), TurnEnd()]
    await provider.aclose()


async def test_a_builtin_call_that_ends_during_the_drain_is_recorded_finished(tmp_path):
    server, events = FakeServer(), Recorder()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], events))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    item = {"id": "x1", "type": "commandExecution", "command": "ls"}
    server.push("item/started", {"threadId": "t1", "turnId": "u1", "item": item})
    await started(events, "x1", "bash", {"command": "ls"})
    turn.cancel()
    server.reply(await server.sent("turn/interrupt"), {})
    with pytest.raises(asyncio.CancelledError):
        await turn
    done = {**item, "status": "completed", "exitCode": 0, "aggregatedOutput": "a"}
    server.push("item/completed", {"threadId": "t1", "turnId": "u1", "item": done})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "interrupted"}})
    await asyncio.wait_for(provider.prepare(), 2)
    assert events.log[-1] == ("finished", "x1", "exit code 0\na")  # not left open in the ledger
    await provider.aclose()


async def test_a_tool_failing_after_its_turn_ended_does_not_poison_the_next_turn(tmp_path):
    server, events = FakeServer(), Recorder()
    gate = asyncio.Event()

    async def late(args: dict) -> ToolResult:
        await gate.wait()
        return ToolResult("late")

    late_tool = ToolSpec("late", "Waits.", {"type": "object"}, late, effect=False)

    async def finished(call_id, name, result):
        raise RuntimeError("a late failure, after the turn")

    events.finished = finished

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    transcript = [{"role": "user", "content": {"text": "hi"}}]
    turn = asyncio.create_task(collect(provider, transcript, [late_tool], events))
    await opened(server)
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
    server.push("item/tool/call", {"callId": "c1", "tool": "late", "arguments": {}}, id=7)
    await started(events, "c1", "late")
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    assert await asyncio.wait_for(turn, 2) == [TurnEnd()]
    gate.set()
    await asyncio.sleep(0.05)  # the tool task fails now, its turn long over
    second = asyncio.create_task(collect(provider, transcript, [late_tool], events))
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u2"}})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u2", "status": "completed"}})
    assert await asyncio.wait_for(second, 2) == [TurnEnd()]
    assert not server.closed
    await provider.aclose()


async def test_a_failing_close_does_not_replace_the_limit_error_of_a_removed_key(tmp_path, monkeypatch):
    from clark.providers import base

    stored = {"key.k2": "sk-1"}
    monkeypatch.setattr(base, "secret", stored.get)
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", tmp_path, str(tmp_path), "key.k2", spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    server.reply(await server.sent("initialize"), {})
    await server.sent("initialized")
    server.reply(await server.sent("account/login/start"), {})
    server.reply(await server.sent("thread/start"), {"thread": {"id": "t1"}})
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    del stored["key.k2"]

    async def broken() -> None:
        raise OSError("close failed")

    server.close = broken
    with pytest.raises(LimitError):
        await collect(provider, [{"role": "user", "content": {"text": "again"}}], [], Recorder())


async def bash_handler(args: dict) -> ToolResult:
    raise AssertionError("Clark's bash must not run when Codex's own shell serves the agent")


def spec(name: str, approval: bool = False) -> ToolSpec:
    return ToolSpec(name, name, {"type": "object"}, bash_handler, effect=True, approval=approval)


def item(type_: str, id_: str, status: str, **fields) -> dict:
    return {"type": type_, "id": id_, "status": status, **fields}


async def native_turn(tmp_path, events, tools):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], tools, events))
    params = await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    return provider, server, turn, params


async def test_codex_opens_its_builtins_where_clark_s_tool_would_run_unasked(tmp_path):
    events = Recorder()
    provider, server, turn, params = await native_turn(tmp_path, events, [ECHO, spec("bash"), spec("web_search")])
    assert not params.get("isolatedDynamicTools")  # unset on purpose: isolation also removes sub-agents and search
    assert (params["approvalPolicy"], params["sandbox"]) == ("untrusted", "danger-full-access")
    assert params["config"] == {
        "features.shell_tool": True,
        "features.unified_exec": True,
        "features.view_image": True,
        "web_search": "live",
    }
    assert [t["name"] for t in params["dynamicTools"]] == ["echo"]  # Clark's bash and search swapped out
    t = {"threadId": "t1", "turnId": "u1"}
    server.push(
        "item/commandExecution/requestApproval", {**t, "itemId": "x1", "command": "echo hi", "kind": "command"}, id=11
    )
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 11, "result": {"decision": "accept"}}
    assert events.log == [("started", "x1", "bash", {"command": "echo hi"})]  # recorded before it ran
    server.push("item/started", {**t, "item": item("commandExecution", "x1", "inProgress", command="echo hi")})
    server.push(
        "item/completed",
        {
            **t,
            "item": item("commandExecution", "x1", "completed", command="echo hi", aggregatedOutput="hi\n", exitCode=0),
        },
    )
    server.push("item/started", {**t, "item": item("commandExecution", "x2", "inProgress", command="ls")})  # known safe
    server.push(
        "item/completed",
        {**t, "item": item("commandExecution", "x2", "failed", command="ls", aggregatedOutput="no\n", exitCode=2)},
    )
    server.push("item/fileChange/requestApproval", {**t, "itemId": "p1", "reason": "edit"}, id=12)
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 12, "result": {"decision": "accept"}}
    server.push("item/completed", {**t, "item": item("fileChange", "p1", "completed", changes=[{"path": "a.txt"}])})
    server.push("item/started", {**t, "item": item("webSearch", "w1", "inProgress", query="clark")})
    server.push("item/completed", {**t, "item": item("webSearch", "w1", "completed", query="clark")})
    server.push("item/agentMessage/delta", {"threadId": "sub", "turnId": "s1", "delta": "a sub-agent's text"})
    server.push("item/agentMessage/delta", {**t, "delta": "done"})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    assert await asyncio.wait_for(turn, 2) == [TextDelta("done"), TurnEnd()]
    assert events.log == [
        ("started", "x1", "bash", {"command": "echo hi"}),
        ("finished", "x1", "exit code 0\nhi\n"),
        ("started", "x2", "bash", {"command": "ls"}),
        ("finished", "x2", "exit code 2\nno\n"),
        ("started", "p1", "apply_patch", {"reason": "edit"}),
        ("finished", "p1", "Patched: a.txt"),
        ("started", "w1", "web_search", {"query": "clark"}),
        ("finished", "w1", "Searched: clark"),
    ]
    await provider.aclose()


async def test_a_call_whose_start_cannot_be_recorded_is_declined(tmp_path):
    class Down(Recorder):
        async def started(self, call_id, name, args):
            raise RuntimeError("database down")

    provider, server, turn, _ = await native_turn(tmp_path, Down(), [spec("bash")])
    approval = {"threadId": "t1", "turnId": "u1", "itemId": "x1", "command": "rm -rf x", "kind": "command"}
    server.push("item/commandExecution/requestApproval", approval, id=11)
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 11, "result": {"decision": "decline"}}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    await provider.aclose()


async def test_a_patch_started_before_its_approval_is_declined_when_its_start_cannot_be_recorded(tmp_path):
    class Down(Recorder):
        async def started(self, call_id, name, args):
            raise RuntimeError("database down")

    provider, server, turn, _ = await native_turn(tmp_path, Down(), [spec("bash")])
    t = {"threadId": "t1", "turnId": "u1"}
    server.push("item/started", {**t, "item": item("fileChange", "p1", "inProgress", changes=[{"path": "a.txt"}])})
    server.push("item/fileChange/requestApproval", {**t, "itemId": "p1", "reason": "edit"}, id=12)
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 12, "result": {"decision": "decline"}}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    assert await asyncio.wait_for(turn, 2) == [TurnEnd()]  # the turn went on
    await provider.aclose()


async def test_a_patch_started_before_its_approval_is_recorded_once(tmp_path):
    events = Recorder()
    provider, server, turn, _ = await native_turn(tmp_path, events, [spec("bash")])
    t = {"threadId": "t1", "turnId": "u1"}
    server.push("item/started", {**t, "item": item("fileChange", "p1", "inProgress", changes=[{"path": "a.txt"}])})
    server.push("item/fileChange/requestApproval", {**t, "itemId": "p1", "reason": "edit"}, id=12)
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 12, "result": {"decision": "accept"}}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    assert [e[:3] for e in events.log if e[0] == "started"] == [("started", "p1", "apply_patch")]
    await provider.aclose()


async def test_without_an_unasked_bash_codex_gets_no_shell_and_no_writes(tmp_path):
    provider, server, turn, params = await native_turn(tmp_path, Recorder(), [spec("bash", approval=True)])
    assert params["sandbox"] == "read-only"  # apply_patch has no switch: the sandbox stops its writes
    assert params["config"] == {
        "features.shell_tool": False,
        "features.unified_exec": False,
        "features.view_image": False,
    }
    assert [t["name"] for t in params["dynamicTools"]] == ["bash"]  # behind its approval, Clark's
    server.push("item/fileChange/requestApproval", {"threadId": "t1", "turnId": "u1", "itemId": "p1"}, id=12)
    assert await asyncio.wait_for(server.inbox.get(), 2) == {"id": 12, "result": {"decision": "decline"}}
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    await provider.aclose()


def test_codexs_windows_go_by_their_length():
    snapshot = {
        "primary": {"usedPercent": 73, "resetsAt": 1798012800, "windowDurationMins": 10080},
        "secondary": {"usedPercent": 5, "resetsAt": None, "windowDurationMins": 43200},
    }
    assert codex.windows(snapshot) == {
        "week": {"percent": 73, "resets_at": "2026-12-23T08:00:00+00:00"},
        "month": {"percent": 5, "resets_at": None},
    }
    assert (
        codex.windows({"primary": {"usedPercent": 1, "windowDurationMins": 60}, "secondary": None})
        == codex.windows(None)
        == {}
    )


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        {"usedPercent": "x", "windowDurationMins": 300},
        {"usedPercent": float("nan"), "windowDurationMins": 300},
        {"usedPercent": -1, "windowDurationMins": 300},
        {"usedPercent": 100, "windowDurationMins": "300"},
        {"usedPercent": 100, "resetsAt": 1798012800000, "windowDurationMins": 300},
    ],
)
def test_a_codex_window_that_cannot_be_read_leaves_the_other(bad):
    good = {"usedPercent": 5.0, "windowDurationMins": 10080}
    assert codex.windows({"primary": bad, "secondary": good}) == {"week": {"percent": 5, "resets_at": None}}
    assert codex.windows("x") == {}


async def test_a_turn_with_an_unreadable_limit_report_still_ends_well(tmp_path):
    server = FakeServer()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], Recorder()))
    await opened(server)
    start = await server.sent("turn/start")
    server.reply(start, {"turn": {"id": "u1"}})
    late = {"usedPercent": "x", "resetsAt": 1798012800000}
    server.push("account/rateLimits/updated", {"rateLimits": {"primary": "x", "secondary": late}})
    server.push("account/rateLimits/updated", {"rateLimits": "x"})
    server.push("turn/completed", {"threadId": "t1", "turn": {"id": "u1", "status": "completed"}})
    await asyncio.wait_for(turn, 2)
    assert provider.windows == {}
    await provider.aclose()


async def test_changed_tools_start_a_new_thread(tmp_path):
    """D-FR: a thread keeps the tools it was started with, so a tool accepted later needs a new one."""
    servers = [FakeServer(), FakeServer()]
    spawned = iter(servers)

    async def spawn():
        return next(spawned)

    async def handler(args):
        return ToolResult("ok")

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    tools: list[ToolSpec] = []

    async def one_turn(server: FakeServer, opening: bool, turn_id: str, *names: str) -> None:
        tools[:] = [ToolSpec(n, "d", {"type": "object"}, handler, effect=False) for n in names]
        turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], tools, Recorder()))
        if opening:
            await opened(server)
        server.reply(await server.sent("turn/start"), {"turn": {"id": turn_id}})
        server.push("turn/completed", {"threadId": "t1", "turn": {"id": turn_id, "status": "completed"}})
        await asyncio.wait_for(turn, 2)

    await one_turn(servers[0], True, "u1", "a")
    await one_turn(servers[0], False, "u2", "a")
    assert not servers[0].closed
    await one_turn(servers[1], True, "u3", "a", "b")
    assert servers[0].closed
    await provider.aclose()


async def test_a_session_whose_cut_turn_never_ends_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(codex, "DRAIN_SECONDS", 0.05)
    server, events = FakeServer(), Recorder()

    async def spawn():
        return server

    provider = CodexProvider("gpt-5.5", signed_in(tmp_path), str(tmp_path), spawn=spawn)
    turn = asyncio.create_task(collect(provider, [{"role": "user", "content": {"text": "hi"}}], [], events))
    await opened(server)
    server.reply(await server.sent("turn/start"), {"turn": {"id": "u1"}})
    await asyncio.sleep(0.05)
    turn.cancel()
    server.reply(await server.sent("turn/interrupt"), {})
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert provider._drain
    await asyncio.wait_for(provider.prepare(), 2)  # turn/completed never comes
    assert provider._rpc is None and not provider._drain
