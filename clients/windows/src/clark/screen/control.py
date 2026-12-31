"""One control session on Windows: `serve_control` answers a controller's `ControlStart`, takes the
computer (notice when in use, PIP stashed, input held, border shown), runs `Observe` and `Act` until the controller
ends it, the owner takes it back (Copilot key), the emergency stop is on, or the socket closes. Every exit releases
the computer at once. Used by `computer-use` (the Main Computer) and the device app.

All screen work (UI Automation, input, capture) runs on one thread of its own (`SCREEN`, COM initialized): UI
Automation's objects stay on the thread that made them, and a long batch never blocks the event loop. Each piece of
screen work is raced against the end of the session: a take-back, the emergency stop or the controller leaving ends
the session without waiting for it, the rest of the batch is refused (`wait` included), and nothing it read is sent.
The releases (hold, border, PIP) run on a thread of their own, never queued behind the screen thread.
`click_at`, `drag`, `long_press` and `move` arrive in screenshot pixels (what the model sees) and are mapped to screen
pixels here with the scale and origin of the last screenshot sent."""

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import comtypes  # imported here, not on the screen thread: the first import initializes COM in its thread
from pydantic import BaseModel

from clark.protocol.contracts import (
    Act,
    Action,
    ActResult,
    BinaryFrame,
    ControlEnd,
    ControlEnded,
    ControlReady,
    ControlReason,
    ControlStart,
    Look,
    Looked,
    Node,
    Observation,
    Observe,
)
from clark.protocol.device import CONTROL_SILENT_SECONDS
from clark.screen import capture, hold, notice, pip, state, uia
from clark.screen.act import Desktop, run_batch

log = logging.getLogger("clark.screen")

CONTROL_PORT = 56340  # `computer-use` on 127.0.0.1 only (D-CS; the owner's range 56340-56349)


def _com() -> None:
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    uia.bind_screen_thread()


SCREEN = ThreadPoolExecutor(1, thread_name_prefix="clark-screen", initializer=_com)


async def on_screen(fn: Callable, *args):
    """`fn(*args)` on the screen thread."""
    return await asyncio.get_running_loop().run_in_executor(SCREEN, fn, *args)


KEY_UP_SECONDS = 2  # how long a refusal keeps its hook for the Copilot key to come up
LOCKED_NOTE = "The computer is locked; Windows does not let Clark read the lock screen."


def _on_monitor(nodes: list[Node], monitor: int | str | None) -> list[Node]:
    """The nodes of the windows on monitor `monitor` (an index); all of them for `"all"` or None."""
    if not isinstance(monitor, int):
        return nodes
    by_i = {n.i: n for n in nodes}
    root: dict[int, int] = {}
    for n in nodes:
        root[n.i] = n.i if n.parent is None else root[n.parent]
    return [n for n in nodes if by_i[root[n.i]].monitor == monitor]


async def serve_look(
    send: Callable[[BaseModel | bytes], Awaitable], look: Look, desktop: Desktop, stopped: asyncio.Event
) -> None:
    """`device_look` (no session): one read and, if asked, one screenshot, answered as `Looked` and a frame. No notice,
    PIP stash, hold, border or input. A locked PC cannot be read by UI Automation from the user session: the answer
    is `ok` with a `note` saying so, never an empty tree without one. The device always answers: a read or capture
    that raises on an unlocked PC is `failed` with the exception class in the note (never its text)."""
    if stopped.is_set():
        await send(Looked.refused(look.seq, "stopped"))
        return
    try:
        looked, shot = await _look(look, desktop)
    except Exception as e:  # anything at all: the controller waits for this one answer with no bound
        log.exception("control: a look failed")
        looked, shot = Looked.refused(look.seq, "failed", f"The screen could not be read ({type(e).__name__})."), None
    await send(looked)
    if shot is not None:
        await send(BinaryFrame.pack(BinaryFrame.SCREEN, look.seq, shot))


async def _look(look: Look, desktop: Desktop) -> tuple[Looked, bytes | None]:
    """The `ok` answer to `look` and its screenshot. Raises on a failure that a locked PC does not explain."""
    locked = await on_screen(state.session_locked) is True
    notes = [LOCKED_NOTE] if locked else []  # whatever the tree holds: UIA may show windows behind the lock
    try:
        obs: Observation | None = await on_screen(desktop.read)
    except Exception:
        if not locked:
            raise
        log.exception("control: the lock screen could not be read")
        obs = None
    nodes = _on_monitor(obs.nodes, look.monitor) if obs else []
    shot = None
    if look.screenshot:
        try:
            shot = (await on_screen(capture.screenshot, look.monitor))[0]
        except capture.UnknownMonitor as e:  # a named refusal, never a silent default
            notes.append(str(e))
        except Exception:
            if not locked:
                raise
            log.exception("control: the lock screen could not be captured")
    note = " ".join(notes) or None
    looked = Looked(
        seq=look.seq,
        outcome="ok",
        note=note,
        app=obs.app if obs else "",
        host=obs.host if obs else None,
        nodes=nodes,
        screenshot=shot is not None,
        width=obs.width if obs else 0,
        height=obs.height if obs else 0,
    )
    return looked, shot


class _Interrupted(Exception):
    pass


class _Ended(Exception):
    def __init__(self, reason: ControlReason | None):
        self.reason: ControlReason | None = reason  # the ControlEnded reason; None: the controller ended or left


class _Guarded:
    """The desktop, refusing every read and action once the session is ending (take-back, the emergency stop or the
    controller gone). `stopped.is_set()` only reads a flag, safe from the screen thread. `wait` and a
    `long_press` hold sleep on `ending`, so the end of the session cuts them short (the button is released at once)."""

    def __init__(self, desktop: Desktop, ending: threading.Event, stopped: asyncio.Event):
        self._desktop, self._ending, self._stopped = desktop, ending, stopped

    def _check(self) -> None:
        if self._ending.is_set() or self._stopped.is_set():
            raise _Interrupted("the session is ending")

    def read(self):
        self._check()
        return self._desktop.read()

    def read_window(self, root):
        self._check()
        return self._desktop.read_window(root)

    def perform(self, node, action):
        self._check()
        if action.op == "wait":
            self._ending.wait((action.ms or 0) / 1000)
            self._check()
            return
        if action.op == "long_press":  # the hold sleeps on `ending` too: the button is released when the session ends
            self._desktop.perform(node, action, pause=self._ending.wait)
            self._check()
            return
        self._desktop.perform(node, action)

    def address(self):
        return self._desktop.address()

    def app(self):
        return self._desktop.app()

    def settle(self, final):
        self._check()
        self._desktop.settle(final)

    def own_foreground(self):
        return self._desktop.own_foreground()

    def end_session(self):
        closer = getattr(self._desktop, "end_session", lambda: None)()
        if closer:
            SCREEN.submit(closer)  # COM calls belong on the screen thread, after any action still running there


def to_screen(actions: list[Action], cap: capture.Capture) -> list[Action]:
    """Screenshot pixels -> virtual-screen pixels for `click_at`, `drag`, `long_press` and `move`
    (screen = round(screenshot / scale) + the capture's left and top; negative on a monitor left of or above the
    primary)."""

    def mapped(a: Action) -> Action:
        if a.op not in ("click_at", "drag", "long_press", "move", "resize"):
            return a
        update = {}
        for k in ("width", "height"):  # a window's size is in screenshot pixels too (no origin)
            if a.op == "resize" and (v := getattr(a, k)) is not None:
                update[k] = round(v / cap.scale)
        for k, origin in (("x", cap.left), ("y", cap.top), ("x2", cap.left), ("y2", cap.top)):
            if (v := getattr(a, k)) is not None:
                update[k] = round(v / cap.scale) + origin
        return a.model_copy(update=update)

    return [mapped(a) for a in actions]


async def serve_control(
    send: Callable[[BaseModel | bytes], Awaitable],
    receive: AsyncIterator[BaseModel],
    desktop: Desktop,
    stopped: asyncio.Event,
    on_stop: Callable[[], object],
    owner: notice.OwnerInput | None = None,
) -> None:
    """One session over one controller link. Returns when it is over; the link is the caller's to close. `on_stop` sets
    the emergency stop when the owner presses Ctrl+Copilot during the hold (called on the hold's thread). `owner` is the
    device app's hooked owner input; without it `GetLastInputInfo` answers."""
    owner = owner or notice.OwnerInput()
    messages = aiter(receive)
    start = await anext(messages, None)
    if isinstance(start, Look):  # `device_look` on `computer-use`'s socket: one answer, no session
        await serve_look(send, start, desktop, stopped)
        return
    if not isinstance(start, ControlStart):
        log.warning("control: the first message was %s, not control_start", type(start).__name__)
        return
    session = start.session
    if stopped.is_set():  # on or unknown; no ControlReady outcome fits: the session ends before it begins
        await send(ControlEnded(session=session, reason="stopped"))
        return
    if await on_screen(state.session_locked) is True:  # `unlock` is for phones
        await send(ControlReady(session=session, outcome="locked"))
        return

    loop = asyncio.get_running_loop()
    taken, ending = asyncio.Event(), threading.Event()

    def take_back() -> None:  # on Hold's own thread; Hold has already freed the owner's input
        ending.set()
        loop.call_soon_threadsafe(taken.set)

    guarded = _Guarded(desktop, ending, stopped)
    the_hold, border, stashed = hold.Hold(owner.seen), notice.Border(), []

    no_border = False
    next_message = asyncio.ensure_future(anext(messages, None))  # read from the start: the controller may leave at once

    def release() -> None:
        for step in (the_hold.stop, border.hide, lambda: pip.restore(stashed), guarded.end_session):
            try:
                step()
            except Exception:  # every release runs, whatever the one before did
                log.exception("control: releasing the computer failed")

    try:
        in_use = await on_screen(notice.in_use, owner)
        if in_use:  # the Copilot key refuses during the notice; every other key is still the owner's
            await on_screen(lambda: the_hold.start(take_back, on_stop, block=False))
            await _notice(start.purpose, taken, stopped, next_message)
        if stopped.is_set() or taken.is_set():
            await send(ControlEnded(session=session, reason="stopped" if stopped.is_set() else "taken_back"))
            if taken.is_set():
                await asyncio.to_thread(the_hold.wait_released, KEY_UP_SECONDS)
            return
        if _left(next_message):  # during the notice: nothing was taken yet, and nobody waits for an answer
            return
        stashed = await on_screen(pip.stash)
        if in_use:
            the_hold.block()
        else:
            await on_screen(the_hold.start, take_back, on_stop)
        try:
            await on_screen(border.show)
        except Exception:  # no session without its border: answered after the releases
            log.exception("control: the border could not be shown")
            no_border = True
        if not no_border and not await on_screen(border.alive):  # gone since show(): still no session without it
            log.error("control: the border is not up")
            no_border = True
        if not no_border:
            await send(ControlReady(session=session, outcome="ok"))
            reason = await _session(send, messages, next_message, guarded, stopped, taken, ending)
            if reason:
                await send(ControlEnded(session=session, reason=reason))
    except Exception:
        log.exception("control: session %s failed", session)
        try:
            await send(ControlEnded(session=session, reason="error"))
        except Exception:  # noqa: BLE001 - the link is gone too
            log.debug("control: the error could not be sent")
    finally:
        ending.set()
        next_message.cancel()
        # off the screen thread (which may still be in an action) and shielded: a second cancellation of this task
        # cannot stop the releases half way
        await asyncio.shield(asyncio.to_thread(release))
        if no_border:
            try:
                await send(ControlReady(session=session, outcome="no_border"))
            except Exception:  # noqa: BLE001 - the link is gone
                log.debug("control: no_border could not be sent")


def _left(next_message: asyncio.Future) -> bool:
    """The controller ended the session or closed its socket (None)."""
    return next_message.done() and isinstance(next_message.result(), ControlEnd | None)


async def _notice(
    purpose: str | None, taken: asyncio.Event, stopped: asyncio.Event, next_message: asyncio.Future
) -> None:
    """The notice for its whole time, or until the owner refuses (Copilot key) or stops, or the controller leaves: it
    leaves the screen then."""
    tasks = [asyncio.ensure_future(c) for c in (notice.notice(purpose=purpose), taken.wait(), stopped.wait())]
    try:
        await asyncio.wait([*tasks, next_message], return_when=asyncio.FIRST_COMPLETED)
        if not _left(next_message):  # any other message waits for the session
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0].done():
            tasks[0].result()  # a notice that could not be shown raises: no control without one
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _session(
    send,
    messages: AsyncIterator[BaseModel],
    next_message: asyncio.Future,
    desktop: _Guarded,
    stopped: asyncio.Event,
    taken: asyncio.Event,
    ending: threading.Event,
) -> ControlReason | None:
    """Observe/Act until the end; the ControlEnded reason, or None when the controller ended or left."""
    last: Observation | None = None
    cap = capture.Capture(1.0, 0, 0)
    waits = [asyncio.ensure_future(taken.wait()), asyncio.ensure_future(stopped.wait())]

    def check() -> None:
        """Raise `_Ended` once the session is over; before every send and after every piece of screen work."""
        if stopped.is_set():
            ending.set()
            raise _Ended("stopped")
        if taken.is_set() or ending.is_set():  # ending is set by the take-back thread before `taken`
            ending.set()
            raise _Ended("taken_back")

    async def screen(fn: Callable, *args) -> Any:
        """`fn(*args)` on the screen thread, raced against the end of the session and the controller leaving."""
        work = asyncio.get_running_loop().run_in_executor(SCREEN, fn, *args)
        work.add_done_callback(lambda f: f.cancelled() or f.exception())  # a result left behind logs nothing
        while not work.done():
            left = [] if next_message.done() else [next_message]
            await asyncio.wait([work, *waits, *left], return_when=asyncio.FIRST_COMPLETED)
            check()
            if not work.done() and next_message.done():
                m = next_message.result()
                if m is None or isinstance(m, ControlEnd):  # the controller is gone: refuse the rest of the batch
                    ending.set()
                    raise _Ended(None)
        try:
            result = work.result()
        except _Interrupted:
            check()
            raise
        check()
        return result

    try:
        while True:
            done, _ = await asyncio.wait(
                [next_message, *waits], timeout=CONTROL_SILENT_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            check()
            if not done:
                log.error(
                    "control: the controller was silent for %s s; the computer is released", CONTROL_SILENT_SECONDS
                )
                raise _Ended("error")
            m = next_message.result()  # None: the socket closed
            if m is None or isinstance(m, ControlEnd):
                return None
            next_message = asyncio.ensure_future(anext(messages, None))
            if isinstance(m, Observe):
                observed: Observation = await screen(desktop.read)
                last = observed.model_copy(update={"seq": m.seq})
                png = None
                if m.screenshot:
                    try:
                        png, cap = await screen(capture.screenshot, m.monitor)
                        last = last.model_copy(update={"screenshot": True})
                    except capture.UnknownMonitor as e:  # Observation has no stop: log it, send no picture
                        log.warning("control: %s", e)
                check()
                await send(last)
                if png is not None:
                    check()
                    await send(BinaryFrame.pack(BinaryFrame.SCREEN, m.seq, png))
            elif isinstance(m, Act):
                if last is None:
                    last = await screen(desktop.read)
                result: ActResult = await screen(run_batch, desktop, m.seq, to_screen(m.actions, cap), last)
                looks = [a for a in m.actions if a.op == "look"]
                png = None
                if looks:
                    try:
                        png, cap = await screen(capture.screenshot, looks[-1].monitor)
                        result = result.model_copy(
                            update={"observation": result.observation.model_copy(update={"screenshot": True})}
                        )
                    except capture.UnknownMonitor as e:  # a named refusal, never a silent default
                        result = result.model_copy(
                            update={"stop": result.stop or "failed", "detail": result.detail or str(e)}
                        )
                last = Observation(**result.observation.model_dump(), seq=m.seq)
                check()
                await send(result)
                if png is not None:
                    check()
                    await send(BinaryFrame.pack(BinaryFrame.SCREEN, m.seq, png))
            else:
                log.warning("control: %s ignored during a session", type(m).__name__)
    except _Ended as e:
        return e.reason
    finally:
        for t in (next_message, *waits):
            t.cancel()
