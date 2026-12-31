"""The local stack watchdog: probes the database, restarts the stack after a lasting outage, tells Core once."""

import asyncio
import logging
import subprocess
import time
from collections.abc import Awaitable, Callable

import httpx

from clark.common.config import Config
from clark.common.http_pool import PROBE_TIMEOUT_SECONDS
from clark.common.wsl import exe_cwd, resolve_exe
from clark.device.overlay import tell_owner
from clark.external.stack import in_distro
from clark.kernel.db import Db
from clark.kernel.proc import core_error

log = logging.getLogger(__name__)

STACK_PROBE_SECONDS = 30
STACK_UNHEALTHY_SECONDS = 120  # failed probes this long: toast, restart; the clock starts again
TOAST_TEXT = "Clark's database is not responding. Restarting it"


class StackWatch:
    def __init__(
        self,
        probe: Callable[[], Awaitable[bool]],
        restart: Callable[[], Awaitable[object]],
        toast: Callable[[], object],
        tell_core: Callable[[int, int], Awaitable[object]],
        clock: Callable[[], float] = time.monotonic,
    ):
        self.probe, self.restart, self.toast, self.tell_core, self.clock = probe, restart, toast, tell_core, clock
        self._began: float | None = None  # first failed probe of the outage; None while healthy
        self._cycle = 0.0  # start of the current wait (the outage start, or the last restart)
        self._restarts = 0
        self._toasted = False

    async def step(self) -> None:
        now = self.clock()
        try:
            healthy = await self.probe()
        except Exception:  # noqa: BLE001 - an unanswered probe is an unhealthy one
            healthy = False
        if healthy:
            if self._began is None:
                return
            try:
                await self.tell_core(int(now - self._began), self._restarts)
            except Exception:  # DB not ready yet: the next healthy probe tells again
                log.exception("telling Core about the stack outage failed")
                return
            self._began, self._restarts, self._toasted = None, 0, False
            return
        if self._began is None:
            self._began = self._cycle = now
            log.warning("the stack does not answer")
        elif now - self._cycle >= STACK_UNHEALTHY_SECONDS:
            if not self._toasted:
                self._toasted = True
                try:
                    self.toast()
                except Exception:
                    log.exception("the stack toast failed")
            self._cycle = now
            self._restarts += 1
            try:
                await self.restart()
            except Exception:
                log.exception("restarting the stack failed")

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except Exception:
                log.exception("stack watch step failed")
            await asyncio.sleep(STACK_PROBE_SECONDS)


def local_watch(cfg: Config, db: Db) -> StackWatch:
    async def probe() -> bool:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS) as http:
            r = await http.post(
                f"{cfg.api_url}/rest/v1/rpc/db_now",
                json={},
                headers={"apikey": cfg.service_key, "Authorization": f"Bearer {cfg.service_key}"},
            )
        return r.status_code == httpx.codes.OK

    async def restart() -> None:
        argv = in_distro("start")  # no provisioning: Docker and the CLI are in place since setup
        proc = await asyncio.create_subprocess_exec(
            *resolve_exe(argv),
            cwd=exe_cwd(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        await proc.wait()

    telling: set[asyncio.Task] = set()  # referenced until done

    def toast() -> None:
        task = asyncio.ensure_future(tell_owner(TOAST_TEXT))
        telling.add(task)
        task.add_done_callback(telling.discard)

    async def tell_core(seconds_down: int, restarts: int) -> None:
        await core_error(
            db,
            f"The local database stack did not answer for {seconds_down} seconds. "
            f"It was restarted {restarts} time(s) and answers again.",
        )

    return StackWatch(probe, restart, toast, tell_core)
