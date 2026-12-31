"""Pairing codes: they end, work once, are guessed at slowly, and the paths before the sign-in say no more than where
the Main PC is."""

import asyncio
import uuid

import httpx
import pytest
from websockets.asyncio.server import serve
from websockets.datastructures import Headers

from clark.common.config import api_host
from clark.external import tunnel
from clark.protocol import ui
from clark.ui_api import ops, pairing, server


class Clock:
    at = 1000.0

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(pairing, "codes", pairing.Codes(clock))
    monkeypatch.setattr(tunnel, "is_set_up", lambda: True)
    return clock


async def call(op: str, **args) -> dict:
    caller = ops.Caller(str(uuid.uuid4()), "windows")
    outcome = await ops.run(None, ui.Call(request=uuid.uuid4(), op=op, args=args), caller)
    assert outcome.ok, outcome.message
    return outcome.data


def find(code: str | None, source: str = "198.51.100.7"):
    headers = Headers({"CF-Connecting-IP": source} | ({} if code is None else {pairing.CODE_HEADER: code}))
    status, _, body, _ = pairing.answer(pairing.FIND_PATH, headers, "127.0.0.1")
    return status, body


def other(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06}"


async def test_a_code_works_once_and_gives_the_address_only(clock):
    started = await call("pairing.start")
    code = started["code"]
    assert len(code) == 6 and started["link"] == f"https://{api_host()}/ui/pair#{code}"
    assert find(code) == (200, f'{{"host": "{api_host()}"}}')
    assert find(code)[0] == 404
    assert await call("pairing.wait", code=code) == {"state": "used"}


async def test_unknown_expired_replaced_and_malformed_are_one_answer(clock):
    unknown = find("123456")
    assert unknown[0] == 404
    first = (await call("pairing.start"))["code"]
    assert find(other(first)) == unknown
    clock.at += pairing.CODE_SECONDS
    assert find(first) == unknown
    second = (await call("pairing.start"))["code"]
    if first != second:
        assert find(first) == unknown
    for bad in (None, "", "12345", "------", second + "0", "١٢٣٤٥٦".encode().decode("latin-1")):
        assert find(bad, "203.0.113.9") == unknown
    assert find(second)[0] == 200


async def test_lookups_are_limited_for_an_address_and_overall(clock):
    code = (await call("pairing.start"))["code"]
    for _ in range(pairing.TRIES):
        assert find(other(code))[0] == 404
    assert find(code)[0] == 429  # the right one too: the limit tells nothing
    for i in range(pairing.TRIES_OVERALL - pairing.TRIES):
        assert find(other(code), f"10.0.0.{i}")[0] == 404
    assert find(code, "192.0.2.1")[0] == 429
    assert len(pairing.codes.tries) == pairing.TRIES_OVERALL
    clock.at += pairing.CODE_SECONDS
    assert find(other(code))[0] == 404


async def test_the_dialog_is_told_when_the_code_is_used_replaced_or_over(clock, monkeypatch):
    monkeypatch.setattr(pairing, "WAIT_SECONDS", 0.05)
    code = (await call("pairing.start"))["code"]
    assert await call("pairing.wait", code=code) == {"waiting": True}
    monkeypatch.setattr(pairing, "WAIT_SECONDS", 10)
    waiting = asyncio.create_task(call("pairing.wait", code=code))
    await asyncio.sleep(0.01)
    assert find(code)[0] == 200
    assert await waiting == {"state": "used"}
    code = (await call("pairing.start"))["code"]
    waiting = asyncio.create_task(call("pairing.wait", code=code))
    await asyncio.sleep(0.01)
    newer = (await call("pairing.start"))["code"]
    assert await waiting == {"state": "ended"}
    clock.at += pairing.CODE_SECONDS
    assert await call("pairing.wait", code=newer) == {"state": "ended"}


async def test_the_link_and_the_page_keep_an_address_with_a_path(clock, monkeypatch):
    monkeypatch.setattr(pairing, "api_host", lambda: "clark.example.com/abcdefghij")
    said = await call("pairing.start")
    assert said["host"] == "clark.example.com/abcdefghij"
    assert said["link"] == f"https://clark.example.com/abcdefghij/ui/pair#{said['code']}"
    # the relay takes the ten characters off before this server sees the path: only the browser knows them
    assert r'encodeURIComponent(location.host + location.pathname.replace(/\/ui\/pair$/, ""))' in pairing.PAGE


async def test_without_a_tunnel_there_is_no_code(clock, monkeypatch):
    """`api_host` is then still the owner's address: the phone would ask another person's Main PC."""
    monkeypatch.setattr(tunnel, "is_set_up", lambda: False)
    caller = ops.Caller(str(uuid.uuid4()), "windows")
    out = await ops.run(None, ui.Call(request=uuid.uuid4(), op="pairing.start", args={}), caller)
    assert out.code == "refused" and "Remote access is not set up" in out.message
    assert pairing.codes.code == ""


async def test_over_http_the_page_and_the_lookup_need_no_sign_in(clock):
    api = server.Api(None)
    async with serve(api.handler, "127.0.0.1", 0, process_request=api.process_request) as listener:
        base = f"http://127.0.0.1:{next(iter(listener.sockets)).getsockname()[1]}"
        code = (await call("pairing.start"))["code"]
        async with httpx.AsyncClient() as http:
            page = await http.get(base + pairing.PAGE_PATH)
            assert page.headers["content-type"].startswith("text/html") and code not in page.text
            assert page.headers["cache-control"] == "no-store" and "Open Clark" in page.text
            found = await http.get(base + pairing.FIND_PATH, headers={pairing.CODE_HEADER: code})
            assert found.json() == {"host": api_host()}
            assert (await http.get(base + "/ui/pair/other")).status_code == 404
