"""Live watch of a table: Realtime is only a wake-up signal; the consumer catches up by query."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, datetime

from realtime import RealtimeSubscribeStates

from clark.kernel.proc import HEARTBEAT_SECONDS, beat_age

log = logging.getLogger(__name__)

VOICE_STALE_SECONDS = 3 * HEARTBEAT_SECONDS  # a `voice` heartbeat this old: voice is gone (as pause.STALE_SECONDS)

SAFETY_READ_SECONDS = 30  # while joined, wake at least this often even without events
REJOIN_DELAY_SECONDS = 2  # pause between a lost channel and the next join attempt


class _Watcher:
    def __init__(self, table: str, filter: str | None, event: str, wake_if: Callable[[dict], bool] | None):
        self.table, self.filter, self.event, self.wake_if = table, filter, event, wake_if
        self.wake = asyncio.Event()

    @property
    def key(self) -> tuple[str, str | None, str]:
        return self.table, self.filter, self.event

    def signal(self) -> None:
        self.wake.set()

    def changed(self, payload) -> None:
        # Runs inside realtime's listen loop: an exception escaping here ends it for every channel.
        try:
            woke = self.wake_if is None or self.wake_if(payload)
        except Exception:  # logged without the payload's values; waking is the safe side
            log.exception("watch %s: wake_if failed; waking", self.table)
            woke = True
        if woke:
            self.wake.set()


class Hub:
    """The process's one Realtime channel: a binding per distinct (table, filter, event) of its watchers, each
    change routed to the watchers of its binding, and one safety timer that wakes every watcher. A binding added after
    the join rejoins the channel once (a joined channel takes no more bindings); a rejoin is a catch-up for everyone."""

    def __init__(self, db):
        self.db = db
        self.watchers: list[_Watcher] = []
        self.bound: set[tuple[str, str | None, str]] = set()  # the bindings of the channel now joined
        self.joined = False
        self.rebuild = asyncio.Event()  # a binding was added: the channel is built again
        self.task: asyncio.Task | None = None

    def add(self, w: _Watcher) -> None:
        self.watchers.append(w)
        if w.key not in self.bound:
            self.rebuild.set()
        elif self.joined:
            w.signal()  # its binding is live already: it only has to read
        if self.task is None or self.task.done():
            self.task = asyncio.ensure_future(self._run())

    def remove(self, w: _Watcher) -> None:
        self.watchers.remove(w)
        if not self.watchers and self.task:
            self.task.cancel()  # its own cleanup removes the channel
            self.task = None

    def _route(self, key: tuple[str, str | None, str]) -> Callable[[dict], None]:
        def on_change(payload) -> None:
            if key[0] == "settings":
                self.db.invalidate_settings()
            for w in list(self.watchers):
                if w.key == key:
                    w.changed(payload)

        return on_change

    def _signal_all(self, catch: bool) -> None:
        if catch and hasattr(self.db, "invalidate_settings"):
            self.db.invalidate_settings()
        for w in list(self.watchers):
            w.signal()

    async def _tick(self) -> None:
        """The one safety timer. While Realtime is down the wake is also a catch-up."""
        while True:
            await asyncio.sleep(SAFETY_READ_SECONDS)
            self._signal_all(catch=not self.joined)

    async def _run(self) -> None:
        tick = asyncio.ensure_future(self._tick())
        try:
            while True:
                self.rebuild.clear()
                lost, ready = asyncio.Event(), asyncio.Event()
                keys = list(dict.fromkeys(w.key for w in self.watchers))

                # Bind this round's events: a dead channel still reports (CLOSED after leave) and
                # must not mark the next channel lost.
                def on_state(status: RealtimeSubscribeStates, error: Exception | None, lost=lost) -> None:
                    if status != RealtimeSubscribeStates.SUBSCRIBED:
                        log.warning("watch: channel %s %s", status.value, error or "")
                        lost.set()

                def on_system(payload, ready=ready) -> None:
                    if payload.extension == "postgres_changes" and payload.status == "ok":
                        ready.set()

                channel = None
                try:
                    self.bound = set(keys)
                    try:
                        channel = self.db.client.channel(f"watch:{uuid.uuid4().hex}")
                        for key in keys:  # tables, never views: Realtime sends changes of tables only
                            table, filter, event = key
                            channel.on_postgres_changes(
                                event, table=table, schema="public", filter=filter, callback=self._route(key)
                            )
                        channel.on_system(on_system)
                        await channel.subscribe(on_state)
                    except Exception as e:  # noqa: BLE001 - connect() re-raises anything after its retries
                        log.warning("watch: cannot join: %r", e)  # building the channel counts too
                        lost.set()
                    if not lost.is_set():
                        await wait_for_postgres_changes(ready, lost)
                    self.joined = not lost.is_set()
                    while not lost.is_set() and not self.rebuild.is_set():
                        if ready.is_set():
                            ready.clear()  # a later "ready" means the server rejoined: catch up again
                            self._signal_all(catch=True)
                        await _first(lost, self.rebuild, ready)
                finally:
                    self.joined = False
                    self.bound = set()
                    try:
                        if channel is not None:
                            await self.db.client.remove_channel(channel)
                    except Exception:  # socket may be down; must not end the hub or mask a cancel
                        log.exception("watch: remove_channel failed")
                if lost.is_set():
                    await asyncio.sleep(REJOIN_DELAY_SECONDS)
        finally:
            tick.cancel()


def _hub(db) -> Hub:
    if (hub := getattr(db, "_hub", None)) is None:
        hub = db._hub = Hub(db)
    return hub


def joined(db) -> bool:
    """Whether this process's Realtime subscriptions are joined now."""
    return _hub(db).joined


async def watch(
    db,
    table: str,
    filter: str | None,
    event: str = "*",
    wake_if: Callable[[dict], bool] | None = None,
) -> AsyncIterator[None]:
    """Yield after every (re)join, after every change, and every SAFETY_READ_SECONDS.
    The consumer's work after each yield must itself be a full read. `event` (INSERT, UPDATE, DELETE or *) picks the
    changes. Changes that arrive while the consumer is busy coalesce into one wake; none is lost. The process's watches
    share one channel (`Hub`): a lost channel is rebuilt and rejoined, forever; while not joined, a yield still happens
    every SAFETY_READ_SECONDS. A change payload for which `wake_if` returns False does not
    wake."""
    hub = _hub(db)
    w = _Watcher(table, filter, event, wake_if)
    hub.add(w)
    try:
        while True:
            await w.wake.wait()
            w.wake.clear()  # before the consumer's read: a change during it wakes the next round
            yield
    finally:
        hub.remove(w)


async def wake_loop(
    db,
    watches: Iterable[tuple[str, str | None, Callable[[dict], bool] | None]],
    step: Callable[[], Awaitable[datetime | None]],
    what: str,
) -> None:
    """Runs `step()` at once, after every wake of the (table, filter, wake_if) watches (their safety read included)
    and when the deadline the last step returned comes. A step that raises is logged and leaves no deadline: the next
    wake tries again, so a failure never loops tight. Changes during a step coalesce into one more step."""
    changed = asyncio.Event()
    changed.set()

    async def follow(table: str, filter: str | None, wake_if: Callable[[dict], bool] | None) -> None:
        async for _ in watch(db, table, filter, wake_if=wake_if):
            changed.set()

    async with asyncio.TaskGroup() as tg:
        for w in watches:
            tg.create_task(follow(*w))
        next_at = None
        while True:
            timeout = None if next_at is None else max(0.0, (next_at - datetime.now(UTC)).total_seconds())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), timeout)
            changed.clear()
            try:
                next_at = await step()
            except Exception:  # DB down: the next wake (at least the safety read) tries again
                log.exception("%s failed", what)
                next_at = None


async def wait_for_postgres_changes(ready: asyncio.Event, lost: asyncio.Event) -> None:
    """Wait until the server says the postgres_changes stream is live, so a catch-up read
    after this cannot miss a change. If that word never comes, catch up anyway after
    SAFETY_READ_SECONDS rather than waiting forever."""
    try:
        await asyncio.wait_for(_first(ready, lost), SAFETY_READ_SECONDS)
    except TimeoutError:
        log.warning("no postgres_changes ready signal after %s s", SAFETY_READ_SECONDS)
    ready.set()


async def _first(*events: asyncio.Event) -> None:
    waits = [asyncio.ensure_future(e.wait()) for e in events]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()


async def follow_conversation(db, open_: asyncio.Event) -> None:
    """An open voice conversation (a `conversations` row with no `closed_at`, and `voice` alive: its heartbeat at most
    VOICE_STALE_SECONDS old on the database's clock) into `open_`, for work that yields the GPU to voice
    (docs/research/memory-eval.md, 2026-12-11). A row a dead `voice` left open does not hold it: the safety read
    (SAFETY_READ_SECONDS) sees the beat go stale or deleted. Fails open, unlike the emergency stop: a failed read
    clears it, because indexing that stalls costs more than a slower voice turn."""
    try:
        async for _ in watch(db, "conversations", None):
            try:
                rows = await db.select("conversations", is_null=("closed_at",))
                open_.set() if rows and await _voice_alive(db) else open_.clear()
            except Exception:  # DB down: no conversation until the next wake reads one
                open_.clear()
                log.exception("reading the open conversation failed")
    finally:  # nothing follows it any more: a thread waiting on it must not wait forever
        open_.clear()


async def _voice_alive(db) -> bool:
    beats = await db.select("heartbeats", kind="process", id="voice")
    if not beats:  # the Supervisor deletes the beat of a process it stopped
        return False
    return beat_age(datetime.fromisoformat(await db.rpc("db_now")), beats[0]["at"]) <= VOICE_STALE_SECONDS


async def follow_estop(
    db,
    stopped: asyncio.Event,
    on_stop: Callable[[], Awaitable[None]] | None = None,
    hold: Callable[[], bool] | None = None,
) -> None:
    """The emergency stop (`system_state.emergency_stop`) into `stopped`, failing closed: cleared only by a read that
    shows it off; a failed read sets it. While `hold()` is true, before or after the read (a local stop whose write has
    not landed), no read clears it. `on_stop` runs after every wake that leaves it set."""
    async for _ in watch(db, "system_state", None):
        try:
            held = bool(hold and hold())  # before the read: a write that lands during it makes the read stale
            (row,) = await db.select("system_state", id=1)
            if row["emergency_stop"] is False and not (held or (hold and hold())):
                stopped.clear()
            else:
                stopped.set()
        except Exception:  # DB down: stopped until the next wake reads it again
            stopped.set()
            log.exception("reading the emergency stop failed")
        if on_stop is not None and stopped.is_set():
            await on_stop()
