"""The heartbeats of the processes that write none themselves (owner, 2026-12-22): the supervisor asks each one whether
it does its work and writes its `process` beat only then. They are shown, never acted on: a process that exits is
restarted by its keeper, cloudflared reconnects by itself and the stack has its own watch."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Container
from http import HTTPStatus

import httpx

from clark.external import llm, tunnel
from clark.kernel import voice_gate
from clark.kernel.db import Db
from clark.supervisor.processes import KEEP_ALIVE

log = logging.getLogger(__name__)

TUNNEL_READY = f"http://127.0.0.1:{tunnel.METRICS_PORT}/ready"  # 200 only while connected to Cloudflare's edge
LLM_HEALTH = f"http://127.0.0.1:{llm.PORT}/health"


async def _answers(http: httpx.AsyncClient, url: str) -> bool:
    return (await http.get(url)).status_code == HTTPStatus.OK


async def _device_connected(db: Db) -> bool:
    """This computer's device app holds its link: device-link pings it and marks the row within 40 s of a silence."""
    from clark.device import link  # Windows libraries: not needed to import this module

    config = link.load_config()
    rows = await db.select("devices", id=config["device_id"]) if config else []
    return bool(rows) and voice_gate.connected(rows[0])


async def _running() -> bool:
    """WSL's keep-alive only sleeps: that it runs is its work, and the beat itself is a write into the distro."""
    return True


def probes(db: Db, http: httpx.AsyncClient) -> dict[str, Callable[[], Awaitable[bool]]]:
    return {
        "tunnel": lambda: _answers(http, TUNNEL_READY),
        "llm": lambda: _answers(http, LLM_HEALTH),
        "device": lambda: _device_connected(db),
        KEEP_ALIVE: _running,
    }


async def beat(
    db: Db, checks: dict[str, Callable[[], Awaitable[bool]]], running: Container[str], desired: Container[str]
) -> None:
    """One round: a beat for each running process that answers; the beat of one that is no longer desired goes, so it
    does not stay listed as down."""

    async def ok(name: str) -> bool:
        try:
            return name in running and await checks[name]()
        except (httpx.HTTPError, OSError, ValueError, KeyError) as e:  # no beat this round: its age shows it
            log.warning("%s does not answer: %r", name, e)
            return False

    wanted = [name for name in checks if name in desired]
    answered = await asyncio.gather(*(ok(name) for name in wanted))
    if rows := [{"kind": "process", "id": name, "at": "now"} for name, up in zip(wanted, answered, strict=True) if up]:
        await db.upsert("heartbeats", rows)
    if gone := [name for name in checks if name not in desired]:
        for row in await db.select("heartbeats", kind="process", in_={"id": gone}):
            await db.delete("heartbeats", kind="process", id=row["id"])
