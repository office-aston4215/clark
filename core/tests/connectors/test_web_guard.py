"""The web guard: only public addresses are ever connected to, and the address connected to is the one checked."""

import asyncio
import socket

import httpcore
import httpx
import pytest

from clark.connectors import web_guard as wg

REFUSED = [
    "127.0.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.1.1",
    "100.100.1.1",
    "0.0.0.0",
    "224.0.0.1",
    "239.1.1.1",
    "255.255.255.255",
    "::1",
    "::",
    "fd00::1",
    "fe80::1",
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.1",
    "2002:7f00:1::",
    "64:ff9b::7f00:1",
    "fe80::1%3",
    "::7f00:1",
    "::a00:1",
    "::ffff:0:7f00:1",
    "fec0::1",
]
ALLOWED = ["8.8.8.8", "1.1.1.1", "2606:4700::1111", "::ffff:8.8.8.8"]


@pytest.mark.parametrize("ip", REFUSED)
def test_non_public_refused(ip):
    assert wg.public_address(ip) is False


@pytest.mark.parametrize("ip", ALLOWED)
def test_public_allowed(ip):
    assert wg.public_address(ip) is True


class Inner:
    def __init__(self):
        self.connected = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append(host)
        return "stream"

    async def sleep(self, seconds):
        pass


def resolver(answers):
    calls = []

    async def resolve(host, port):
        calls.append(host)
        return answers.pop(0) if answers else []

    return resolve, calls


async def test_connects_to_the_checked_address_not_the_name():
    resolve, calls = resolver([["93.184.216.34"], ["127.0.0.1"]])  # a second answer would be a rebinding
    inner = Inner()
    stream = await wg.GuardedBackend(resolve, inner).connect_tcp("example.com", 443)
    assert stream == "stream"
    assert inner.connected == ["93.184.216.34"]
    assert calls == ["example.com"]  # resolved once: the connect does not resolve again


async def test_one_private_address_refuses_the_host():
    resolve, _ = resolver([["93.184.216.34", "10.0.0.5"]])
    inner = Inner()
    with pytest.raises(wg.UrlRefused, match="example.com"):
        await wg.GuardedBackend(resolve, inner).connect_tcp("example.com", 443)
    assert inner.connected == []


class Dead(Inner):
    """`dead` addresses refuse the connection; `silent` ones never answer."""

    def __init__(self, dead=(), silent=()):
        super().__init__()
        self.dead, self.silent = dead, silent

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        await super().connect_tcp(host, port)
        if host in self.dead:
            raise httpcore.ConnectError(host)
        if host in self.silent:
            await asyncio.Event().wait()
        return f"stream to {host}"


V6, V4 = "2606:4700::1111", "93.184.216.34"


@pytest.mark.parametrize("fault", ["dead", "silent"])
async def test_the_next_address_is_tried_when_the_first_does_not_answer(fault):
    resolve, calls = resolver([[V6, V4], ["127.0.0.1"]])
    inner = Dead(**{fault: [V6]})
    async with asyncio.timeout(5):
        assert await wg.GuardedBackend(resolve, inner).connect_tcp("example.com", 443) == f"stream to {V4}"
    assert inner.connected == [V6, V4]
    assert calls == ["example.com"]  # the retry does not resolve again: no unchecked answer comes in


async def test_every_address_dead_is_the_connection_error():
    resolve, _ = resolver([[V6, V4]])
    inner = Dead(dead=[V6, V4])
    with pytest.raises(httpcore.ConnectError, match=V6):
        await wg.GuardedBackend(resolve, inner).connect_tcp("example.com", 443)
    assert inner.connected == [V6, V4]


@pytest.mark.parametrize("bad", REFUSED)
@pytest.mark.parametrize("place", [0, 1, 2])
async def test_no_address_is_tried_when_any_is_not_public(bad, place):
    """Every address is judged before the first connection, wherever the bad one stands and whatever is dead."""
    addresses = [V6, V4]
    addresses.insert(place, bad)
    resolve, _ = resolver([addresses])
    inner = Dead(dead=[V6, V4])
    with pytest.raises(wg.UrlRefused):
        await wg.GuardedBackend(resolve, inner).connect_tcp("example.com", 443)
    assert inner.connected == []


async def test_unresolvable_host_refused():
    resolve, _ = resolver([[]])
    with pytest.raises(wg.UrlRefused):
        await wg.GuardedBackend(resolve, Inner()).connect_tcp("nowhere.invalid", 80)


def test_client_uses_the_guard_and_ignores_proxies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    client = wg.guarded_client(timeout=httpx.Timeout(10.0))
    assert isinstance(client._transport._pool._network_backend, wg.GuardedBackend)
    assert client._trust_env is False
    assert client.follow_redirects is True and client.max_redirects == 5


async def test_a_page_loads_from_the_second_address():
    """Over real sockets: nothing listens on 127.0.0.2, and the stream the race won carries the whole answer."""

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    resolve, calls = resolver([["127.0.0.2", "127.0.0.1"]])
    async with (
        server,
        wg.guarded_client(timeout=httpx.Timeout(10.0), resolver=resolve, public=lambda ip: True) as client,
    ):
        assert (await client.get(f"http://example.test:{port}/")).text == "hello"
    assert calls == ["example.test"]


async def test_real_loopback_server_is_never_reached():
    """A server this test owns on 127.0.0.1: the guard refuses before any connection, so it never accepts one."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.setblocking(False)
    port = server.getsockname()[1]
    try:
        async with wg.guarded_client(timeout=httpx.Timeout(5.0)) as client:
            with pytest.raises(wg.UrlRefused):
                await client.get(f"http://127.0.0.1:{port}/")
        with pytest.raises(BlockingIOError):
            server.accept()  # nothing connected
    finally:
        server.close()
