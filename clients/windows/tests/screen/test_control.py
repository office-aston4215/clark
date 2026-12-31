import asyncio
import threading
import time
import uuid

import pytest

from clark.protocol.contracts import (
    Act,
    Action,
    ActResult,
    BinaryFrame,
    ControlEnd,
    ControlEnded,
    ControlReady,
    ControlStart,
    Look,
    Looked,
    Node,
    Observation,
    Observe,
)
from clark.screen import control

SESSION = uuid.uuid4()


class FakeDesktop:
    def __init__(self):
        self.performed: list[Action] = []
        self.in_perform = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def read(self) -> Observation:
        return Observation(app="notepad", host=None, nodes=[], screenshot=False, width=2560, height=1440, seq=0)

    def read_window(self, root) -> Observation:
        return self.read()

    def perform(self, node, action):
        self.in_perform.set()
        self.release.wait(5)
        self.performed.append(action)

    def address(self):
        return None

    def app(self):
        return "notepad.exe"

    def settle(self, final):
        pass

    def own_foreground(self):
        return False


class Screen:
    """Fake hold, border, PIP, notice and lock state, recording what ran."""

    def __init__(self, monkeypatch, locked=False, in_use=False, border_fails=False, border_dead=False):
        self.calls: list[str] = []
        self.take_back = None
        self.during_notice = lambda: asyncio.sleep(0)
        screen = self

        class Hold:
            def __init__(self, on_owner_input=None):
                pass

            def start(self, on_take_back, on_stop, block=True):
                screen.take_back, screen.on_stop = on_take_back, on_stop
                screen.calls.append("hold.start" if block else "hold.listen")

            def block(self):
                screen.calls.append("hold.block")

            def wait_released(self, seconds):
                screen.calls.append("key up")

            def stop(self):
                screen.calls.append("hold.stop")

        class Border:
            def show(self):
                screen.calls.append("border.show")
                if border_fails:
                    raise OSError("no overlay")

            def alive(self):
                return not border_dead

            def hide(self):
                screen.calls.append("border.hide")

        async def notice(purpose=None):
            self.calls.append("notice")
            self.purpose = purpose
            await self.during_notice()

        monkeypatch.setattr(control.hold, "Hold", Hold)
        monkeypatch.setattr(control.notice, "Border", Border)
        monkeypatch.setattr(control.notice, "notice", notice)
        monkeypatch.setattr(control.notice, "in_use", lambda owner: in_use)
        monkeypatch.setattr(control.pip, "stash", lambda: self.calls.append("stash") or ["pip"])
        monkeypatch.setattr(control.pip, "restore", lambda s: self.calls.append(f"restore {s}"))
        monkeypatch.setattr(control.state, "session_locked", lambda: locked)
        monkeypatch.setattr(
            control.capture, "screenshot", lambda monitor=None: (b"\x89PNG", control.capture.Capture(0.5, 0, 0))
        )


class Link:
    """The controller's side: messages in through a queue (None closes the socket), everything sent recorded."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list = []
        self.got = asyncio.Event()

    async def send(self, m):
        self.sent.append(m)
        self.got.set()

    async def receive(self):
        while (m := await self.inbox.get()) is not None:
            yield m

    async def next(self, kind):
        while not any(isinstance(m, kind) for m in self.sent):
            self.got.clear()
            await asyncio.wait_for(self.got.wait(), 5)
        return next(m for m in self.sent if isinstance(m, kind))


def run(link, desktop, stopped=None, on_stop=lambda: None):
    return asyncio.create_task(
        control.serve_control(link.send, link.receive(), desktop, stopped or asyncio.Event(), on_stop)
    )


RELEASED = ["hold.stop", "border.hide", "restore ['pip']"]


async def test_locked_answers_locked(monkeypatch):
    screen, link = Screen(monkeypatch, locked=True), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=True))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlReady(session=SESSION, outcome="locked")]
    assert screen.calls == []


async def test_session_runs_and_ends(monkeypatch):
    screen, link, stops = Screen(monkeypatch, in_use=True), Link(), []
    task = run(link, FakeDesktop(), on_stop=lambda: stops.append(1))
    await link.inbox.put(ControlStart(session=SESSION, unlock=False, purpose="Read the mail"))
    assert (await link.next(ControlReady)).outcome == "ok"
    assert (
        screen.calls == ["hold.listen", "notice", "stash", "hold.block", "border.show"]
        and screen.purpose == "Read the mail"
    )
    await link.inbox.put(Observe(seq=1, screenshot=True))
    obs = await link.next(Observation)
    assert obs.seq == 1 and obs.screenshot
    await link.next(bytes)
    assert BinaryFrame.unpack(link.sent[-1])[:2] == (BinaryFrame.SCREEN, 1)
    await link.inbox.put(ControlEnd(session=SESSION, reason="done"))
    await asyncio.wait_for(task, 5)
    assert screen.calls[-3:] == RELEASED
    assert screen.on_stop() is None and stops == [1]  # the hold got the caller's stop


async def test_border_failure_ends_no_border_before_any_action(monkeypatch):
    screen, link = Screen(monkeypatch, border_fails=True), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.inbox.put(Observe(seq=1, screenshot=False))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlReady(session=SESSION, outcome="no_border")]  # no observation, nothing acted on
    assert screen.calls[-3:] == RELEASED  # the releases ran before the answer


async def until(condition) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


KEYS = [Action(op="key", keys="a"), Action(op="key", keys="enter")]


async def test_controller_drop_releases(monkeypatch):
    """The socket closes while an action hangs: everything is released before that action returns, and the rest of
    the batch never runs."""
    screen, link, desktop = Screen(monkeypatch), Link(), FakeDesktop()
    desktop.release.clear()
    task = run(link, desktop)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Act(seq=1, actions=KEYS))
    await asyncio.to_thread(desktop.in_perform.wait, 5)
    await link.inbox.put(None)  # the controller is gone
    await asyncio.wait_for(task, 5)
    assert screen.calls[-3:] == RELEASED and desktop.performed == []  # the first key is still hanging
    desktop.release.set()
    await control.on_screen(lambda: None)  # the screen thread has finished the batch
    assert [a.keys for a in desktop.performed] == ["a"]
    assert not any(isinstance(m, ControlEnded | ActResult) for m in link.sent)


async def test_estop_ends_session_stopped(monkeypatch):
    screen, link, stopped = Screen(monkeypatch), Link(), asyncio.Event()
    task = run(link, FakeDesktop(), stopped)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    stopped.set()
    assert await link.next(ControlEnded) == ControlEnded(session=SESSION, reason="stopped")
    await asyncio.wait_for(task, 5)
    assert screen.calls[-3:] == RELEASED


async def test_estop_releases_while_an_action_hangs(monkeypatch):
    screen, link, stopped, desktop = Screen(monkeypatch), Link(), asyncio.Event(), FakeDesktop()
    desktop.release.clear()
    task = run(link, desktop, stopped)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Act(seq=1, actions=KEYS))
    await asyncio.to_thread(desktop.in_perform.wait, 5)
    stopped.set()
    assert (await link.next(ControlEnded)).reason == "stopped"
    await asyncio.wait_for(task, 5)
    assert screen.calls[-3:] == RELEASED and desktop.performed == []  # released before the action returned
    desktop.release.set()
    await control.on_screen(lambda: None)
    assert [a.keys for a in desktop.performed] == ["a"]  # the second key was never pressed
    assert not any(isinstance(m, ActResult) for m in link.sent)


async def test_wait_cut_short_by_take_back(monkeypatch):
    screen, link = Screen(monkeypatch), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Act(seq=1, actions=[Action(op="wait", ms=600_000)]))
    await asyncio.sleep(0.1)
    threading.Thread(target=screen.take_back).start()
    assert (await link.next(ControlEnded)).reason == "taken_back"
    await asyncio.wait_for(task, 5)
    await asyncio.wait_for(control.on_screen(lambda: None), 2)  # the screen thread is free again


async def test_read_in_flight_is_not_sent(monkeypatch):
    """A read that was running when the owner took the computer back is dropped, not sent."""
    screen, link, desktop = Screen(monkeypatch), Link(), FakeDesktop()
    gate, reading = threading.Event(), threading.Event()
    plain = desktop.read

    def slow_read():
        reading.set()
        gate.wait(5)
        return plain()

    desktop.read = slow_read
    task = run(link, desktop)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Observe(seq=1, screenshot=True))
    await asyncio.to_thread(reading.wait, 5)
    threading.Thread(target=screen.take_back).start()
    assert (await link.next(ControlEnded)).reason == "taken_back"
    gate.set()
    await asyncio.wait_for(task, 5)
    await control.on_screen(lambda: None)
    assert not any(isinstance(m, Observation | bytes) for m in link.sent)


def test_guarded_desktop_refuses_after_the_end():
    ending = threading.Event()
    guarded = control._Guarded(FakeDesktop(), ending, asyncio.Event())
    assert guarded.read().app == "notepad"
    ending.set()
    with pytest.raises(control._Interrupted):
        guarded.read()
    with pytest.raises(control._Interrupted):
        guarded.perform(None, Action(op="key", keys="a"))


async def test_second_cancel_still_restores_pip(monkeypatch):
    screen, link = Screen(monkeypatch), Link()
    stopping, go_on = threading.Event(), threading.Event()

    class SlowHold(control.hold.Hold):  # the fake from Screen, its stop slow
        def stop(self):
            stopping.set()
            go_on.wait(5)
            screen.calls.append("hold.stop")

    monkeypatch.setattr(control.hold, "Hold", SlowHold)
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    task.cancel()
    await asyncio.to_thread(stopping.wait, 5)
    task.cancel()  # a second cancellation while the releases run
    with pytest.raises(asyncio.CancelledError):
        await task
    go_on.set()
    await until(lambda: "restore ['pip']" in screen.calls)
    assert screen.calls[-3:] == RELEASED


async def test_estop_on_refuses_start(monkeypatch):
    screen, link, stopped = Screen(monkeypatch), Link(), asyncio.Event()
    stopped.set()
    task = run(link, FakeDesktop(), stopped)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlEnded(session=SESSION, reason="stopped")]
    assert screen.calls == []


async def test_take_back_ends_session(monkeypatch):
    screen, link = Screen(monkeypatch), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    threading.Thread(target=screen.take_back).start()  # Hold calls it on a thread of its own
    assert await link.next(ControlEnded) == ControlEnded(session=SESSION, reason="taken_back")
    await asyncio.wait_for(task, 5)
    assert screen.calls[-3:] == RELEASED


@pytest.mark.parametrize("by", ["taken_back", "stopped"])
async def test_the_copilot_key_refuses_during_the_notice(monkeypatch, by):
    screen, link, stopped = Screen(monkeypatch, in_use=True), Link(), asyncio.Event()

    async def refused():
        if by == "stopped":  # Ctrl + Copilot: the stop, then the take-back
            stopped.set()
        threading.Thread(target=screen.take_back).start()  # Hold calls it on a thread of its own
        await asyncio.sleep(60)  # the rest of the notice is cut short

    screen.during_notice = refused
    task = run(link, FakeDesktop(), stopped)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlEnded(session=SESSION, reason=by)]  # never ready, nothing taken
    assert "hold.block" not in screen.calls and "stash" not in screen.calls and "border.show" not in screen.calls
    assert screen.calls[-3] == "hold.stop"


async def test_a_notice_that_cannot_be_shown_ends_the_session(monkeypatch):
    screen, link = Screen(monkeypatch, in_use=True), Link()

    async def fails():
        raise OSError("no toasts")

    screen.during_notice = fails
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlEnded(session=SESSION, reason="error")] and "hold.block" not in screen.calls


async def test_click_at_mapped_to_screen_pixels(monkeypatch):
    """The model clicks in screenshot pixels; the desktop gets screen pixels (scale 0.5 in the fake)."""
    Screen(monkeypatch)
    link, desktop = Link(), FakeDesktop()
    task = run(link, desktop)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Observe(seq=1, screenshot=True))
    await link.next(bytes)
    actions = [Action(op="click_at", x=100, y=50), Action(op="drag", x=1, y=2, x2=3, y2=4)]
    await link.inbox.put(Act(seq=2, actions=actions))
    assert (await link.next(ActResult)).done == 2
    await link.inbox.put(None)
    await asyncio.wait_for(task, 5)
    assert [(a.x, a.y, a.x2, a.y2) for a in desktop.performed] == [(200, 100, None, None), (2, 4, 6, 8)]


def test_click_on_second_monitor_translated():
    cap = control.capture.Capture(0.5, 1920, 0)
    actions = [
        Action(op="click_at", x=100, y=50),
        Action(op="drag", x=1, y=2, x2=3, y2=4),
        Action(op="long_press", x=10, y=10),
        Action(op="move", x=0, y=0),
        Action(op="click", target=1),
    ]
    got = [(a.x, a.y, a.x2, a.y2) for a in control.to_screen(actions, cap)]
    assert got == [
        (2120, 100, None, None),
        (1922, 4, 1926, 8),
        (1940, 20, None, None),
        (1920, 0, None, None),
        (None, None, None, None),
    ]
    left_of = control.to_screen([Action(op="click_at", x=100, y=50)], control.capture.Capture(1.0, -1920, -200))
    assert (left_of[0].x, left_of[0].y) == (-1820, -150)


def test_window_move_and_resize_scaled():
    cap = control.capture.Capture(0.5, 1920, 0)
    a = control.to_screen([Action(op="move", x=10, y=20), Action(op="resize", width=300, height=200)], cap)
    assert (a[0].x, a[0].y) == (1940, 40) and (a[1].width, a[1].height) == (600, 400)


def test_move_before_any_screenshot_uses_screen_pixels():
    """Before the first screenshot the mapping is the identity at the origin: x and y are screen pixels, those of the
    tree's rects (and the SYSTEM text says so). Not an error: the tree is the model's only coordinates then."""
    first = control.to_screen([Action(op="move", x=10, y=20)], control.capture.Capture(1.0, 0, 0))
    assert (first[0].x, first[0].y) == (10, 20)


async def test_look_on_unknown_monitor_fails_by_name(monkeypatch):
    Screen(monkeypatch)

    def refuse(monitor=None):
        raise control.capture.UnknownMonitor("There is no monitor 5; monitors are 0 to 1.")

    monkeypatch.setattr(control.capture, "screenshot", refuse)
    link = Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Act(seq=3, actions=[Action(op="look", monitor=5)]))
    res = await link.next(ActResult)
    assert res.stop == "failed" and "no monitor 5" in res.detail and not res.observation.screenshot
    await link.inbox.put(None)
    await asyncio.wait_for(task, 5)


async def test_look_sends_a_screenshot(monkeypatch):
    Screen(monkeypatch)
    link = Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await link.inbox.put(Act(seq=3, actions=[Action(op="look")]))
    assert (await link.next(ActResult)).observation.screenshot
    assert BinaryFrame.unpack(await link.next(bytes))[:2] == (BinaryFrame.SCREEN, 3)
    await link.inbox.put(None)
    await asyncio.wait_for(task, 5)


async def test_border_gone_before_ready_ends_no_border(monkeypatch):
    screen, link = Screen(monkeypatch, border_dead=True), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await asyncio.wait_for(task, 5)
    assert link.sent == [ControlReady(session=SESSION, outcome="no_border")]
    assert screen.calls[-3:] == RELEASED


def node(i, role, name, parent=None, monitor=None):
    return Node(
        i=i,
        parent=parent,
        role=role,
        name=name,
        value=None,
        states=[],
        rect=(0, 0, 1, 1),
        rid=None,
        actions=[],
        monitor=monitor,
    )


class Windows(FakeDesktop):
    def __init__(self, nodes=()):
        super().__init__()
        self.nodes = list(nodes)

    def read(self):
        return Observation(app="notepad", host=None, nodes=self.nodes, screenshot=False, width=10, height=10, seq=0)


async def look_once(link, desktop, stopped=None, **fields):
    await link.inbox.put(Look(seq=7, screenshot=fields.pop("screenshot", True), **fields))
    await asyncio.wait_for(run(link, desktop, stopped), 5)


async def test_look_answers_without_session(monkeypatch):
    Screen(monkeypatch)
    link = Link()
    desktop = Windows([node(0, "window", "Notes", monitor=0), node(1, "edit", "Body", parent=0)])
    await look_once(link, desktop)
    looked, frame = link.sent
    assert isinstance(looked, Looked) and looked.outcome == "ok" and looked.seq == 7 and looked.screenshot
    assert [n.name for n in looked.nodes] == ["Notes", "Body"] and looked.note is None
    assert BinaryFrame.unpack(frame)[:2] == (BinaryFrame.SCREEN, 7)
    assert desktop.performed == []  # no input of any kind


async def test_look_shows_no_border(monkeypatch):
    screen, link = Screen(monkeypatch, in_use=True), Link()
    await look_once(link, Windows())
    assert screen.calls == []  # no notice, no PIP stash, no hold, no border


async def test_look_refused_when_stopped(monkeypatch):
    Screen(monkeypatch)
    link, stopped = Link(), asyncio.Event()
    stopped.set()
    await look_once(link, Windows([node(0, "window", "Secret")]), stopped)
    (looked,) = link.sent  # no frame, nothing read
    assert looked.outcome == "stopped" and looked.nodes == [] and not looked.screenshot


async def test_look_locked_pc_says_so(monkeypatch):
    Screen(monkeypatch, locked=True)
    link = Link()
    await look_once(link, Windows())
    looked = link.sent[0]
    assert looked.outcome == "ok" and looked.nodes == []
    assert looked.note == "The computer is locked; Windows does not let Clark read the lock screen."


async def test_look_filters_one_monitor(monkeypatch):
    Screen(monkeypatch)
    link = Link()
    nodes = [
        node(0, "window", "A", monitor=0),
        node(1, "button", "a1", parent=0),
        node(2, "window", "B", monitor=1),
        node(3, "button", "b1", parent=2),
    ]
    await look_once(link, Windows(nodes), monitor=1, screenshot=False)
    assert [n.name for n in link.sent[0].nodes] == ["B", "b1"] and len(link.sent) == 1


class Broken(Windows):
    def read(self):
        raise RuntimeError("uia gone")


async def test_look_read_failure_answers_failed(monkeypatch):
    Screen(monkeypatch)
    link = Link()
    await look_once(link, Broken())
    (looked,) = link.sent  # always answered, no frame
    assert (looked.outcome, looked.nodes) == ("failed", [])
    assert looked.note == "The screen could not be read (RuntimeError)."


async def test_look_capture_failure_answers_failed(monkeypatch):
    Screen(monkeypatch)

    def boom(monitor=None):
        raise OSError("grab failed")

    monkeypatch.setattr(control.capture, "screenshot", boom)
    link = Link()
    await look_once(link, Windows([node(0, "window", "Notes", monitor=0)]))
    (looked,) = link.sent
    assert (looked.outcome, looked.nodes) == ("failed", [])
    assert looked.note == "The screen could not be read (OSError)."


async def test_look_locked_pc_with_a_tree_still_says_so(monkeypatch):
    Screen(monkeypatch, locked=True)

    def refuse(monitor=None):
        raise control.capture.UnknownMonitor("There is no monitor 5; monitors are 0 to 1.")

    monkeypatch.setattr(control.capture, "screenshot", refuse)
    link = Link()
    await look_once(link, Windows([node(0, "window", "Notepad", monitor=0)]), monitor=5)
    looked = link.sent[0]
    assert looked.outcome == "ok"
    assert control.LOCKED_NOTE in looked.note and "no monitor 5" in looked.note  # joined, neither lost


async def test_look_locked_pc_non_empty_tree_keeps_the_note(monkeypatch):
    Screen(monkeypatch, locked=True)
    link = Link()
    await look_once(link, Windows([node(0, "window", "Notepad", monitor=0)]))
    looked = link.sent[0]
    assert [n.name for n in looked.nodes] == ["Notepad"] and looked.note == control.LOCKED_NOTE


async def test_look_lock_check_failure_answers_failed(monkeypatch):
    Screen(monkeypatch)

    def boom():
        raise OSError("wts gone")

    monkeypatch.setattr(control.state, "session_locked", boom)
    link = Link()
    await look_once(link, Windows([node(0, "window", "Notes", monitor=0)]))
    (looked,) = link.sent  # exactly one answer, no frame
    assert (looked.outcome, looked.nodes) == ("failed", [])
    assert looked.note == "The screen could not be read (OSError)."


async def test_look_monitor_filter_failure_answers_failed(monkeypatch):
    Screen(monkeypatch)

    def boom(nodes, monitor):
        raise KeyError(3)

    monkeypatch.setattr(control, "_on_monitor", boom)
    link = Link()
    await look_once(link, Windows([node(0, "window", "Notes", monitor=0)]))
    (looked,) = link.sent
    assert (looked.outcome, looked.nodes) == ("failed", [])
    assert looked.note == "The screen could not be read (KeyError)."


def test_long_press_hold_ends_with_the_session():
    """A take-back, the emergency stop or the controller leaving cuts a long press short: the button is released at
    once, not after the model's `ms`."""
    ending = threading.Event()

    class Pressing(FakeDesktop):
        down = False

        def perform(self, node, action, pause=None):
            self.down = True
            try:
                pause(60)
            finally:
                self.down = False

    desktop = Pressing()
    guarded = control._Guarded(desktop, ending, asyncio.Event())
    threading.Timer(0.1, ending.set).start()
    started = time.monotonic()
    with pytest.raises(control._Interrupted):
        guarded.perform(None, Action(op="long_press", x=1, y=1, ms=60000))
    assert time.monotonic() - started < 5 and not desktop.down


async def test_a_silent_controller_loses_the_computer(monkeypatch):
    """A controller that hangs with its socket open: the device releases itself, with nobody's help."""
    monkeypatch.setattr(control, "CONTROL_SILENT_SECONDS", 0.2, raising=False)
    screen, link = Screen(monkeypatch), Link()
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.next(ControlReady)
    await asyncio.wait_for(task, 5)
    assert link.sent[-1] == ControlEnded(session=SESSION, reason="error")
    assert screen.calls[-3:] == RELEASED


async def test_long_work_is_not_silence(monkeypatch):
    """The limit runs from the end of the last work: an action longer than it ends nothing."""
    monkeypatch.setattr(control, "CONTROL_SILENT_SECONDS", 0.3, raising=False)
    Screen(monkeypatch)
    link, desktop = Link(), FakeDesktop()
    desktop.release.clear()
    task = run(link, desktop)
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.inbox.put(Act(seq=1, actions=[Action(op="key", keys="enter")]))
    await asyncio.sleep(0.6)
    desktop.release.set()
    await link.next(ActResult)
    await link.inbox.put(ControlEnd(session=SESSION, reason="done"))
    await asyncio.wait_for(task, 5)
    assert not [m for m in link.sent if isinstance(m, ControlEnded)]


@pytest.mark.parametrize("last", [None, ControlEnd(session=SESSION, reason="stopped")])
async def test_a_controller_that_leaves_during_the_notice_takes_nothing(monkeypatch, last):
    screen, link = Screen(monkeypatch, in_use=True), Link()
    screen.during_notice = lambda: asyncio.sleep(60)
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await until(lambda: "notice" in screen.calls)
    await link.inbox.put(last)
    await asyncio.wait_for(task, 5)  # not the notice's whole time
    assert link.sent == [] and not {"stash", "hold.block", "border.show"} & set(screen.calls)
    assert "hold.stop" in screen.calls


async def test_a_message_that_came_during_the_notice_is_kept(monkeypatch):
    screen, link = Screen(monkeypatch, in_use=True), Link()
    screen.during_notice = lambda: asyncio.sleep(0.1)
    task = run(link, FakeDesktop())
    await link.inbox.put(ControlStart(session=SESSION, unlock=False))
    await link.inbox.put(Observe(seq=1, screenshot=False))
    assert (await link.next(Observation)).seq == 1
    await link.inbox.put(None)
    await asyncio.wait_for(task, 5)
