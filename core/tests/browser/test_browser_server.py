import asyncio
import json
import logging

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from clark.browser import server
from clark.browser.answers import Answer, Refused
from clark.common import config

KEY = {"X-Clark-Key": "test-control-key"}


class Engine:
    def __init__(self):
        self.started, self.ended = asyncio.Event(), asyncio.Event()

    async def run(self, agent, op, args):
        if op == "read":
            return Answer(f"{agent} read", "page", b"png")
        if op == "click":
            raise Refused("No.", "no_tab", "why")
        if op == "type":
            raise RuntimeError("the secret")
        self.started.set()
        try:
            await asyncio.sleep(60)
        finally:
            self.ended.set()


@pytest.fixture
async def running(monkeypatch):
    monkeypatch.setattr(config, "control_key", lambda: KEY["X-Clark-Key"])
    s = server.BrowserServer(Engine(), asyncio.Event())
    async with server.listen(s, "127.0.0.1", 0) as srv:
        s.url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/browser"
        yield s


async def ask(s, op, args=None):
    async with connect(s.url, additional_headers=KEY) as ws:
        await ws.send(json.dumps({"agent": "a", "op": op, "args": args or {}}))
        return json.loads(await asyncio.wait_for(ws.recv(), 5))


async def test_answers_and_refusals(running, caplog):
    assert await ask(running, "read") == {
        "text": "a read",
        "page": "page",
        "code": None,
        "effect": "completed",
        "image": "cG5n",
    }
    assert await ask(running, "click") == {"text": "No.", "page": "why", "code": "no_tab", "effect": "none"}
    assert (await ask(running, "close"))["code"] == "invalid_arguments"  # not an operation, though the engine has it
    with caplog.at_level(logging.DEBUG):
        assert (await ask(running, "type"))["code"] == "browser_error"
    assert "the secret" not in caplog.text


async def test_only_with_the_key_and_never_from_a_page(running):
    async with connect(running.url, additional_headers={"X-Clark-Key": "wrong"}) as ws:
        with pytest.raises(ConnectionClosed):
            await ws.recv()
        assert ws.close_code == server.REFUSED
    with pytest.raises(InvalidStatus):
        async with connect(running.url, origin="http://evil.example", additional_headers=KEY):
            pass


async def test_the_emergency_stop_ends_and_refuses_operations(running):
    waiting = asyncio.create_task(ask(running, "owner"))
    await asyncio.wait_for(running.engine.started.wait(), 5)
    running.stopped.set()
    assert (await waiting)["code"] == "stopped" and running.engine.ended.is_set()
    assert (await ask(running, "read"))["code"] == "stopped"


async def test_a_cancelled_call_ends_its_operation(running):
    waiting = asyncio.create_task(ask(running, "owner"))
    await asyncio.wait_for(running.engine.started.wait(), 5)
    waiting.cancel()
    await asyncio.wait_for(running.engine.ended.wait(), 5)
