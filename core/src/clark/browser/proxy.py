"""The way out of Clark's browser (D-GD): a SOCKS5 proxy on 127.0.0.1 that Chrome makes every connection through. A page
can send a request nowhere else: images, scripts, frames, redirects, WebSockets, workers and other windows are all
connections. Each one resolves the host once, by `web_guard`'s rules, and goes to an address that was checked, so a DNS
answer that changes (rebinding) reaches nothing of the owner's. TLS stays between Chrome and the site: only bytes
pass."""

import asyncio
import contextlib
import logging
import socket
import winreg
from asyncio import staggered
from collections.abc import Callable, Coroutine
from functools import partial

from clark.connectors.web_guard import NEXT_SECONDS, UrlRefused, checked, public_address, resolve

log = logging.getLogger(__name__)

# WebRTC speaks UDP to any address a page names, past any proxy, unless told not to; TCP is left to it, through this
# one. Chrome leaves loopback and link-local addresses out of a proxy unless told `<-loopback>`.
SWITCHES = ("--proxy-bypass-list=<-loopback>", "--webrtc-ip-handling-policy=disable_non_proxied_udp")


def owners_proxy() -> bool:
    """Windows is set to use a proxy (or a proxy script), which Chrome would have used."""
    with (
        contextlib.suppress(OSError),
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key,
    ):
        for name in ("ProxyEnable", "AutoConfigURL"):
            with contextlib.suppress(OSError):
                if winreg.QueryValueEx(key, name)[0]:
                    return True
    return False


async def _take(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        if not (part := await asyncio.get_running_loop().sock_recv(sock, size - len(data))):
            raise EOFError
        data += part
    return data


async def _pass(near: socket.socket, far: socket.socket) -> None:
    loop, room = asyncio.get_running_loop(), memoryview(bytearray(1 << 16))
    while got := await loop.sock_recv_into(near, room):
        await loop.sock_sendall(far, room[:got])


async def _reach(ip: str, port: int) -> socket.socket:
    six = ":" in ip
    sock = socket.socket(socket.AF_INET6 if six else socket.AF_INET)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        await asyncio.get_running_loop().sock_connect(sock, (ip, port, 0, 0) if six else (ip, port))
    except BaseException:
        sock.close()
        raise
    return sock


class Proxy:
    """Plain sockets, not asyncio's streams: those log a traceback for each connection the other end resets."""

    def __init__(self, public: Callable[[str], bool] = public_address, resolver=resolve):
        """`public` and `resolver` are for the tests."""
        self._public, self._resolver = public, resolver
        self._listener: socket.socket | None = None
        self._tasks: set[asyncio.Task] = set()

    def start(self) -> list[str]:
        """Chrome's switches for it."""
        if self._listener is None:
            self._listener = socket.create_server(("127.0.0.1", 0))
            self._listener.setblocking(False)
            self._run(self._accept(self._listener))
            if owners_proxy():
                log.warning("browser: Windows' proxy setting is not used; Clark's browser connects directly")
        return [f"--proxy-server=socks5://127.0.0.1:{self._listener.getsockname()[1]}", *SWITCHES]

    async def close(self) -> None:
        for task in (tasks := list(self._tasks)):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._listener is not None:
            self._listener.close()
            self._listener = None

    def _run(self, coro: Coroutine) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                near, _ = await asyncio.get_running_loop().sock_accept(listener)
            except OSError as e:  # it was gone before it was taken
                log.debug("browser: proxy: %s", e)
                await asyncio.sleep(0.01)
                continue
            self._run(self._serve(near))

    async def _serve(self, near: socket.socket) -> None:
        with (
            near,
            contextlib.suppress(OSError, EOFError, ValueError),
        ):  # an end went away, or it was no browser that spoke
            loop = asyncio.get_running_loop()
            near.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            version, methods = await _take(near, 2)
            if version != 5:
                return
            await _take(near, methods)
            await loop.sock_sendall(near, b"\5\0")
            _, command, _, kind, size = await _take(near, 5)
            if (command, kind) != (1, 3):  # Chrome only connects, and gives the host as text, an address too
                return
            host, port = (await _take(near, size)).decode("ascii"), int.from_bytes(await _take(near, 2))
            try:
                addresses = await checked(host, port, self._resolver, self._public)
                far, _, failed = await staggered.staggered_race(
                    [partial(_reach, ip, port) for ip in addresses], NEXT_SECONDS
                )
                if far is None:
                    raise OSError(f"{host}: {failed}")
            except (OSError, UrlRefused) as e:
                log.debug("browser: proxy: %s", e)
                # "host unreachable": Chrome blames the host, not the proxy
                await loop.sock_sendall(near, b"\5\4\0\1" + bytes(6))
                return
            with far:
                await loop.sock_sendall(near, b"\5\0\0\1" + bytes(6))
                ways = [asyncio.ensure_future(_pass(near, far)), asyncio.ensure_future(_pass(far, near))]
                try:
                    await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for way in ways:
                        way.cancel()
                    await asyncio.gather(*ways, return_exceptions=True)
