"""One Agent's executor: the wake that reads its work, the runs it starts, the heartbeats of their leases."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from clark.agent import approvals
from clark.agent.conversation import ConversationContext
from clark.agent.ledger import LeaseLost
from clark.agent.mcp_client import McpServers
from clark.agent.monitors import monitoring
from clark.agent.run import core_run
from clark.agent.run.core_run import CORE, cancel_once
from clark.agent.run.task_run import TaskRuns
from clark.agent.tools.device import abandon_own
from clark.kernel.db import Db
from clark.kernel.google import GoogleApi
from clark.kernel.live import watch
from clark.kernel.proc import HEARTBEAT_SECONDS
from clark.protocol.voice_link import CoreStop
from clark.providers.base import together

log = logging.getLogger(__name__)


class _ConfigChanged(Exception):
    pass


class Executor(TaskRuns):
    async def run(self) -> None:
        """Runs until cancelled, or returns when the agent's own row differs from `agent_row` (configuration
        is read at start; the supervisor starts the process again, which reads the new one)."""
        core = self.core_run
        if core:  # a crash mid-span left rows streaming; with their deltas they hold what was said
            for row in await self.db.select("messages", is_null=("to_agent",), from_agent=self.id, streaming=True):
                await self.db.rpc("span_finish", p_id=row["id"], p_unheard=False)
        # a lasting Google failure: the superior hears from an Agent, the owner from Core
        GoogleApi.report = self._report
        await abandon_own(self.db, self.id)  # device tasks of a run that died
        await approvals.settle_executing(self.db, self.id)  # approved calls a dead process was running
        async with self._mcp_servers(), asyncio.TaskGroup() as self._tg, self._ending_device_jobs():
            background = [
                self._tg.create_task(self._watch("message_content", f"to_agent=eq.{self.id}")),
                # delivery rows have no routing columns: any delivery change wakes, the read applies the filter
                self._tg.create_task(self._watch("message_delivery", None)),
                self._tg.create_task(self._watch("events", f"agent_id=eq.{self.id}")),
                # a decision opens a waiting task; a beat or a close (state not open) is no reason to read
                self._tg.create_task(self._watch("tasks", f"agent_id=eq.{self.id}", _task_opened)),
                self._tg.create_task(self._watch("system_state", None)),
                self._tg.create_task(self._watch("agents", f"id=eq.{self.id}")),
                self._tg.create_task(self._heartbeats()),
            ]
            if core:
                background.append(self._tg.create_task(core.voice.run(core_run.VOICE_URL)))
            if self.mcp and self.mcp.configured:  # in `background`: a config change must end it with the rest
                background.append(self._tg.create_task(monitoring(self.db, self.agent, self.mcp)))
                background.append(self._tg.create_task(self._mcp_changes(self.mcp)))
            while True:
                await self._wake.wait()
                self._wake.clear()
                try:
                    await self._reconcile()
                except _ConfigChanged:
                    break
                except Exception:  # DB down: the next wake (at least the safety read) tries again
                    log.exception("reading the next work failed")
            log.info("agent row changed; stopping so the process starts again with it")
            for job in self._jobs.values():
                cancel_once(job)  # the runs release their tasks back to open
            for task in background:
                task.cancel()
            if core and core.warm:
                core.warm.cancel()  # the task group waits for it otherwise, and a drain may never end

    @asynccontextmanager
    async def _mcp_servers(self):
        """The Agent's MCP servers, started for the process's life; closed after its runs and device tasks
        end."""
        # starts them; a run waits for them, not this
        self.mcp = await McpServers.open(self.db, self.agent, self._report)
        try:
            yield
        finally:
            await self.mcp.aclose()

    @asynccontextmanager
    async def _ending_device_jobs(self):
        """The executor's end (its row changed, shutdown) ends its device tasks: each closes its row `abandoned`."""
        try:
            yield
        finally:
            jobs = list(self._device_jobs)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            # The late notes those ends started: awaited, not cancelled. Only pending ones: gather returns a done task
            # without yielding, before its done callback leaves the set.
            while late := [j for j in self._device_jobs if not j.done()]:
                await asyncio.gather(*late, return_exceptions=True)

    # --- waking and choosing work

    async def _watch(self, table: str, filter: str | None, wake_if: Callable[[dict], bool] | None = None) -> None:
        async for _ in watch(self.db, table, filter, wake_if=wake_if):
            self._wake.set()

    async def _mcp_changes(self, mcp: McpServers) -> None:
        """The owner's changes on the Connections page reach the servers this process runs, also in the middle of a
        run."""
        async for _ in watch(self.db, "mcp_servers", None):
            try:
                await mcp.reconcile()
            except Exception:  # DB down: the next wake (at least the safety read) tries again
                log.exception("reconciling the MCP servers failed")

    async def _heartbeats(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            for task_id in list(self._active):
                if task_id not in self._active:  # its run ended during an earlier beat
                    continue
                stamp = self._progress.get(task_id, 0.0)
                busy = self._busy[task_id].busy() if task_id in self._busy else False
                if not busy and stamp == self._beaten.get(task_id):
                    continue  # no stream item, tool start or finish since the last beat, and nothing running
                try:
                    await self.ledger.beat(task_id, self._active[task_id])
                    self._beaten[task_id] = stamp
                except LeaseLost:  # the sweep took it: the next read cancels the run
                    log.warning("task %s was taken by the stall sweep", task_id)
                    self._wake.set()
                except Exception:  # a missed beat must not stop the beats of other tasks
                    log.exception("heartbeat of task %s failed", task_id)

    async def _reconcile(self) -> None:
        """A full read, one call (agent_wake): end the run when the agent's row changed, stop or interrupt runs, take
        in the inbox, start runs for open tasks."""
        core = self.core_run
        held = dict(self._active)  # before the read: a run that claims during it is not judged by an older row
        # Only this method starts runs. One that ends from here on may still be listed below: its end wakes again.
        running = set(self._jobs)
        wake = await self.db.rpc("agent_wake", p_agent=self.id)
        if wake["agent"] != self.agent:
            raise _ConfigChanged
        if core:
            core.stopped = wake["emergency_stop"]
        if wake["emergency_stop"]:
            for job in self._jobs.values():
                cancel_once(job)
            return
        if core and wake.get("core_stop") != core.stop_at:  # a new stamp: the owner's Stop (`chat.stop`), acted on once
            core.stop_at = wake.get("core_stop")
            core.owner_stop()
        if self._retry:
            self._retry.cancel()
            self._retry = None
        if wake["next_retry"]:  # a held event task is read again once its backoff ends
            due = (datetime.fromisoformat(wake["next_retry"]) - datetime.now(UTC)).total_seconds()
            self._retry = asyncio.get_running_loop().call_later(max(due, 0) + 0.5, self._wake.set)
        for task in wake["tasks"]:
            lost = (run := held.get(task["id"])) and task["run_id"] != run  # the sweep reopened it under this run
            if lost and (job := self._jobs.get(CORE if core else task["id"])):
                cancel_once(job)  # the next wake starts a new run
        open_now = {t["id"] for t in wake["tasks"]}
        if gone := [task_id for task_id in held if task_id not in open_now]:  # closed or parked since the run took it
            for task in await self.db.select("tasks", in_={"id": gone}):
                # Closed by another hand (task_cancel clears run_id); the run's own close keeps its run_id.
                ended = task["state"] in ("done", "failed") and task["run_id"] != held[task["id"]]
                if ended and (job := self._jobs.get(CORE if core else task["id"])):
                    cancel_once(job)  # Core: its other tasks are released and run again
        inbox = [(item["kind"], item["row"]) for item in wake["inbox"]]
        owner = any(kind == "message" and row["from_agent"] is None for kind, row in inbox)
        if core and owner and core.voice.state.open:
            # Typed or spoken, the speech stops at once, also when the run already ended and only playback
            # goes on; `voice` ignores the stop when nothing plays.
            core.voice.send(CoreStop())
        if core and CORE in running:
            # Events, Agent messages and reports wait for the next run; an owner message interrupts this one.
            if owner and (job := self.core_job()):
                self.interrupt(job)
            return
        if core and (owner or not core.voice.state.open):
            core.held = False  # the owner's words arrived, or the conversation ended without them
        opens, received = [], []
        for kind, row in inbox:
            if kind == "event":
                # Clark's own title (D-AG): a title goes unfenced into reports to Core, and an event's body (a mail
                # subject, a calendar summary) comes from outside. The body itself stays fenced in the prompt.
                opens.append({"title": f"Event {row['id']} from {row['source']}", "origin_event_id": row["id"]})
                continue
            received.append(row)
            opens.append({"title": row["body"].split("\n", 1)[0], "origin_message_id": row["id"]})
        tasks, found = [], wake["tasks"]
        if inbox:  # one call opens them and lists all
            found, _ = await together(self.ledger.open(opens), self._loop_watches(received))
        for task in found:
            if task["id"] in running or task["id"] in wake["held"]:
                continue
            if task["id"] in self._parked:
                if task["state"] == "running" and task["restarts"] <= self._parked[task["id"]]:
                    continue  # failed here; it runs again once the supervisor's stall sweep reopens it
                del self._parked[task["id"]]  # open again (an event_fail whose answer was lost) or reopened
            tasks.append(task)
        if core:
            if tasks and not core.held:
                self._start(CORE, tasks, core.conv)
        else:
            for task in tasks:
                self._start(task["id"], [task], None)

    def _start(self, key: str, tasks: list[dict], conv: ConversationContext | None) -> None:
        assert self._tg is not None, "started inside run()"
        job = self._tg.create_task(self._run_work(tasks, conv))
        self._jobs[key] = job

        def ended(_: asyncio.Task) -> None:
            self._jobs.pop(key, None)
            self._wake.set()  # whatever arrived during the run is read now

        job.add_done_callback(ended)

    async def _loop_watches(self, messages: list[dict]) -> None:
        for message in messages:
            await self._loop_watch(message)

    async def _loop_watch(self, message: dict) -> None:
        """Reports a thread once, at the first message past `agents.loop_report_after` an Agent receives."""
        after = await self.db.setting("agents.loop_report_after")
        thread_id = message["thread_id"]
        if thread_id in self._thread_counts:  # every message of the thread, both directions (`send` counts ours)
            n = self._thread_counts[thread_id] = self._thread_counts[thread_id] + 1
        else:  # first sight in this process: read the thread once, then count in memory
            thread = await self.db.select("messages", order="created_at", thread_id=thread_id)
            n = self._thread_counts[thread_id] = [m["id"] for m in thread].index(message["id"]) + 1
        if n > after and thread_id not in self._reported:
            await self._report(
                f"Thread {message['thread_id']} has passed {after} messages ({n} so far). Nothing was stopped."
            )
            self._reported.add(thread_id)  # after the write: a lost report is tried again


async def wait_for_model(db: Db, agent_row: dict) -> None:
    """An Agent with no model, or one its provider no longer offers, cannot run a turn. Says so once (Core: an
    owner report; any other Agent: an error report to its superior, D-GH) unless the same unread one is already there,
    then returns once the Agent's row changes, so the supervisor starts the process again with the new row."""
    slug = agent_row["slug"]
    gone = agent_row.get("model_gone") and agent_row["model"]
    body = (
        f"{slug}'s model {gone['model']} is no longer offered; pick another on the Agents page of the Clark app."
        if gone
        else f"{slug} has no model configured; set it on the Agents page of the Clark app."
    )
    if agent_row.get("human_channel"):
        row = {"from_agent": agent_row["id"], "body": body, "label": "report"}
        same = {"label": "report", "is_null": ("read_at", "to_agent")}
    else:
        to = await db.superior(agent_row["id"])
        row = {"from_agent": agent_row["id"], "to_agent": to, "body": body, "kind": "error"}
        same = {"to_agent": to, "kind": "error", "is_null": ("read_at",)}
    if not await db.select("messages", from_agent=agent_row["id"], body=body, **same):
        await db.insert("messages", row)

    async for _ in watch(db, "agents", f"id=eq.{agent_row['id']}"):
        if await db.select("agents", id=agent_row["id"]) != [agent_row]:
            return


def _task_opened(payload: dict) -> bool:
    """A tasks change worth a read: an insert, an update to `open` (an unwait, a release, a note) or a close (a cancel
    ends the run holding the task). A beat or a claim changes nothing the next read would start. No record (Realtime
    dropped it) wakes."""
    data = payload.get("data") or {}
    record = data.get("record")
    return not (data.get("type") == "UPDATE" and record and record.get("state") not in ("open", "done", "failed"))
