"""The test guards every member's conftest imports: no test reaches the installed Clark's loopback services, and
no `screen` test drives the owner's desktop unless asked."""

import asyncio
import os
import socket
from datetime import datetime, timedelta

import pytest

INSTALLED_PORTS = range(56320, 56350)  # the installed Clark's loopback services (docs/environment.md)
# above any step of the WSL VM's clock seen (0.5 s back every 32 s, timesyncd) and its offset to Windows'
CLOCK_MARGIN_SECONDS = 5
_bound: set[int] = set()  # ports this test process listens on itself (a test's own listener)
_refused: list[str] = []  # a reconnect loop may swallow the refusal: the test fails at teardown anyway


async def made_since(db) -> str:
    """The `since` of "rows made from here on" (`gt created_at`): the database's clock less a margin. That clock steps
    back now and then, so a row made after a plain `db_now()` can be stamped before it: the test would neither see nor
    remove it. The margin takes in nothing else, as every test removes its rows (D-AW)."""
    return (datetime.fromisoformat(await db.rpc("db_now")) - timedelta(seconds=CLOCK_MARGIN_SECONDS)).isoformat()


def _refuse_installed(host, port) -> None:
    port = int(port)
    if host in ("127.0.0.1", "localhost", "::1") and port in INSTALLED_PORTS and port not in _bound:
        _refused.append(f"{host}:{port}")
        raise ConnectionRefusedError(f"a test reached the installed Clark on {host}:{port}")


@pytest.fixture(autouse=True)
def no_installed_services():
    """No test connects to the installed Clark's services, which run beside the isolated stack on its database."""
    create, connect, bind = asyncio.BaseEventLoop.create_connection, socket.socket.connect, socket.socket.bind

    def sock_bind(self, address):
        bind(self, address)
        if isinstance(address, tuple):
            _bound.add(self.getsockname()[1])

    async def create_connection(self, protocol_factory, host=None, port=None, *a, **kw):
        if port is not None:
            _refuse_installed(host, port)
        return await create(self, protocol_factory, host, port, *a, **kw)

    def sock_connect(self, address):
        if isinstance(address, tuple):
            _refuse_installed(*address[:2])
        return connect(self, address)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio.BaseEventLoop, "create_connection", create_connection)
        mp.setattr(socket.socket, "connect", sock_connect)
        mp.setattr(socket.socket, "bind", sock_bind)
        yield
    _bound.clear()
    refused, _refused[:] = sorted(set(_refused)), []
    if refused:
        pytest.fail(f"the test tried to reach the installed Clark: {', '.join(refused)}")


def pytest_collection_modifyitems(config, items):
    """`screen` tests drive the owner's real desktop: only `scripts\\pc-control-check.cmd` sets CLARK_SCREEN_TESTS=1."""
    if os.environ.get("CLARK_SCREEN_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="needs the owner's desktop (set CLARK_SCREEN_TESTS=1)")
    for item in items:
        if item.get_closest_marker("screen"):
            item.add_marker(skip)
