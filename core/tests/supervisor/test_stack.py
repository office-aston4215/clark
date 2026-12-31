"""The stack watchdog. Fakes and a fake clock; no database, no WSL."""

import asyncio

from clark.supervisor.stack import STACK_PROBE_SECONDS, STACK_UNHEALTHY_SECONDS, StackWatch


class Rig:
    def __init__(self, restart_fails=False, tell_fails=0):
        self.now, self.healthy = 1000.0, True
        self.restarts, self.toasts, self.told = 0, 0, []
        self.restart_fails, self.tell_fails = restart_fails, tell_fails
        self.watch = StackWatch(self.probe, self.restart, self.toast, self.tell_core, clock=lambda: self.now)

    async def probe(self):
        return self.healthy

    async def restart(self):
        self.restarts += 1
        if self.restart_fails:
            raise OSError("wsl missing")

    def toast(self):
        self.toasts += 1

    async def tell_core(self, seconds_down, restarts):
        if self.tell_fails:
            self.tell_fails -= 1
            raise RuntimeError("db down")
        self.told.append((seconds_down, restarts))

    def tick(self, seconds=STACK_PROBE_SECONDS):
        self.now += seconds
        asyncio.run(self.watch.step())


def test_no_restart_before_120s():
    r = Rig()
    r.healthy = False
    for _ in range(STACK_UNHEALTHY_SECONDS // STACK_PROBE_SECONDS):  # first failure + 3 more = 90 s
        r.tick()
    assert (r.restarts, r.toasts) == (0, 0)


def test_restart_and_toast_once_per_outage():
    r = Rig()
    r.healthy = False
    for _ in range(2 * STACK_UNHEALTHY_SECONDS // STACK_PROBE_SECONDS + 1):  # two full cycles
        r.tick()
    assert (r.restarts, r.toasts) == (2, 1)


def test_core_told_once_when_back():
    r = Rig()
    r.healthy = False
    for _ in range(STACK_UNHEALTHY_SECONDS // STACK_PROBE_SECONDS + 1):
        r.tick()
    r.healthy = True
    r.tick()
    r.tick()
    assert r.told == [(STACK_UNHEALTHY_SECONDS + STACK_PROBE_SECONDS, 1)]


def test_core_told_again_when_the_first_report_failed():
    r = Rig(tell_fails=1)
    r.healthy = False
    r.tick()
    r.healthy = True
    r.tick()
    assert r.told == []
    r.tick()
    r.tick()
    assert len(r.told) == 1


def test_restart_failure_keeps_cycling():
    r = Rig(restart_fails=True)
    r.healthy = False
    for _ in range(2 * STACK_UNHEALTHY_SECONDS // STACK_PROBE_SECONDS + 1):
        r.tick()
    assert r.restarts == 2


def test_toast_failure_does_not_stop_the_restart():
    r = Rig()
    r.toast = lambda: (_ for _ in ()).throw(OSError("no toaster"))
    r.watch = StackWatch(r.probe, r.restart, r.toast, r.tell_core, clock=lambda: r.now)
    r.healthy = False
    for _ in range(STACK_UNHEALTHY_SECONDS // STACK_PROBE_SECONDS + 1):
        r.tick()
    assert r.restarts == 1
