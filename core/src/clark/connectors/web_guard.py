"""An HTTP client that reaches only public addresses (D-DW). Every connection, each redirect hop included, resolves
the host once, refuses it when any address is not public, and connects to the checked addresses themselves,
the next one when one does not answer: a DNS answer that changes between check and connect (rebinding) cannot reach the
owner's machines. TLS still verifies the host name, since httpcore passes the origin's name to the TLS handshake, not
the address."""

import asyncio
import ipaddress
import socket
from asyncio import staggered
from functools import partial

import httpcore
import httpx

CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale, where the device link lives
NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))  # can embed any IPv4
NEXT_SECONDS = 0.25  # the next address of a host is tried beside a slow one, as browsers do (RFC 8305)
USER_AGENT = "Mozilla/5.0 (compatible; Clark)"


class UrlRefused(Exception):
    """A host Clark never fetches from: it resolves to no address, or to one that is not public."""


def public_address(ip: str) -> bool:
    """True only for a global unicast address. IPv4 inside IPv6 (mapped, 6to4) is judged as the IPv4 it holds."""
    addr = ipaddress.ip_address(ip.split("%", 1)[0])  # a scope id (fe80::1%3) is not part of the address
    if isinstance(addr, ipaddress.IPv6Address):
        if any(addr in net for net in NAT64):
            return False
        addr = addr.ipv4_mapped or addr.sixtofour or addr
    if isinstance(addr, ipaddress.IPv4Address) and addr in CGNAT:
        return False
    return addr.is_global and not (addr.is_multicast or addr.is_reserved or getattr(addr, "is_site_local", False))


async def resolve(host: str, port: int) -> list[str]:
    """Every address the host resolves to (an IP literal resolves to itself)."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):  # no such name, or no name at all
        return []
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def checked(host: str, port: int, resolver=resolve, public=public_address) -> list[str]:
    """The host's addresses, resolved once: connect to these, not to the name. UrlRefused when any is not public."""
    addresses = await resolver(host, port)
    if not addresses:
        raise UrlRefused(f"{host} does not resolve to any address.")
    if bad := [a for a in addresses if not public(a)]:
        raise UrlRefused(f"{host} resolves to a non-public address ({bad[0]}); Clark does not fetch from it.")
    return addresses


class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, resolver=resolve, inner: httpcore.AsyncNetworkBackend | None = None, public=public_address):
        self._resolve, self._public = resolver, public
        self._inner: httpcore.AsyncNetworkBackend = inner or httpcore.AnyIOBackend()  # pyright: ignore[reportAttributeAccessIssue]  # typed as a fallback stub

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = await checked(host, port, self._resolve, self._public)
        connect = partial(
            self._inner.connect_tcp,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        stream, _, failed = await staggered.staggered_race([partial(connect, ip) for ip in addresses], NEXT_SECONDS)
        if stream is None:
            raise next(e for e in failed if e is not None)
        return stream

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise UrlRefused("Unix sockets are not fetched from.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_client(
    *, timeout: httpx.Timeout, max_redirects: int = 5, resolver=resolve, public=public_address
) -> httpx.AsyncClient:
    """An AsyncClient whose every connection passes the guard; proxies from the environment are ignored. `public` is
    for the tests."""
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    # httpx 0.28 takes no network backend; the pool is rebuilt with the same TLS context and the guard (pinned version).
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=transport._pool._ssl_context, network_backend=GuardedBackend(resolver, public=public)
    )
    return httpx.AsyncClient(
        transport=transport,
        trust_env=False,
        follow_redirects=True,
        max_redirects=max_redirects,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
    )
