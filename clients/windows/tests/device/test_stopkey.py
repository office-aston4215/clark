import threading

from clark.device.stopkey import StopKey, pressed
from clark.screen.hold import (
    LCONTROL,
    LLKHF_INJECTED,
    LLKHF_UP,
    LSHIFT,
    LWIN,
    RCONTROL,
    VK_F23,
)

COPILOT_KEYS = [(LWIN, True), (LSHIFT, True), (VK_F23, True)]
PRESS = [(LWIN, True), (LSHIFT, True), (VK_F23, True), (VK_F23, False), (LSHIFT, False), (LWIN, False)]
NEXT = 7  # what the fake CallNextHookEx returns


class Clock:
    ms = 1000


def keys(ctrl: bool, **callbacks) -> tuple[StopKey, Clock]:
    """A StopKey whose live Ctrl state is `ctrl` (the real one is GetAsyncKeyState) and whose clock is the returned
    one's `ms`."""
    key, clock = StopKey(**callbacks), Clock()
    key._ctrl = lambda: ctrl
    key._now = lambda: clock.ms
    return key, clock


def stops(key: StopKey, events, injected: bool = False) -> list[bool]:
    return [key.feed(vk, down, injected)[0] for vk, down in events]


def posted(key: StopKey) -> list:
    """The callbacks the hook queued for its worker thread (none runs: the hook is not started in tests)."""
    calls = []
    while not key._calls.empty():
        calls.append(key._calls.get())
    return calls


def hook(key: StopKey, vk: int, down: bool, injected: bool = False) -> int:
    """What the hook procedure returns for one event: NEXT when it calls CallNextHookEx, 1 when it drops it."""
    flags = (0 if down else LLKHF_UP) | (LLKHF_INJECTED if injected else 0)
    return 1 if key.handle(vk, flags) else NEXT


def test_ctrl_copilot_is_stop():
    assert pressed(VK_F23, True, frozenset({LWIN, LSHIFT}), ctrl=True)
    key, _ = keys(ctrl=True)
    assert stops(key, [(LCONTROL, True), *COPILOT_KEYS]) == [False] * 3 + [True]


def test_copilot_alone_is_not_stop():
    assert not pressed(VK_F23, True, frozenset({LWIN, LSHIFT}), ctrl=False)
    key, _ = keys(ctrl=False)
    assert not any(stops(key, COPILOT_KEYS))
    assert not pressed(VK_F23, False, frozenset({LWIN, LSHIFT}), ctrl=True)  # the release is not the press


def test_stale_ctrl_never_makes_a_plain_copilot_press_a_stop():
    """A Ctrl whose key-up was missed (Ctrl+Alt+Del, Win+L) is not trusted: the live state decides."""
    key, _ = keys(ctrl=False)
    stops(key, [(LCONTROL, True)])  # its release never arrives
    assert not any(stops(key, COPILOT_KEYS))


def test_ctrl_pressed_before_the_hook_still_counts():
    key, _ = keys(ctrl=True)  # no Ctrl event was ever seen; the live state shows it down
    assert stops(key, COPILOT_KEYS) == [False, False, True]


def test_injected_keys_are_not_the_owners():
    key, _ = keys(ctrl=True)
    stops(key, [(LWIN, True), (LSHIFT, True)], injected=True)
    assert stops(key, [(VK_F23, True)], injected=True) == stops(key, [(VK_F23, True)]) == [False]


def test_a_hook_that_cannot_be_installed_does_not_stop_the_app(monkeypatch, caplog):
    from clark.device import __main__ as app

    def refused(self, on_stop):
        raise OSError("hook refused")

    monkeypatch.setattr(StopKey, "start", refused)
    fake = type("D", (), {"stop_callback": lambda self, loop: lambda: None})()
    assert app.start_stop_key(fake, None, bool) is None  # type: ignore[arg-type]  # logged, the app runs on
    assert "stop key is not available" in caplog.text


def test_the_app_wires_press_hold_and_tap_to_voice_on_the_loop(monkeypatch):
    from clark.device import __main__ as app

    monkeypatch.setattr(StopKey, "start", lambda self, on_stop: None)
    calls = []
    voice = type(
        "V",
        (),
        {
            "pre_listen": lambda self: calls.append("pre_listen"),
            "drop_pre_listen": lambda self, why="dropped": calls.append(f"drop {why}"),
        },
    )()
    connected = [True]

    def ask(message):
        calls.append(type(message).__name__)
        return connected[0]

    device = type("D", (), {"stop_callback": lambda self, loop: lambda: None, "voice": voice})()
    loop = type("L", (), {"call_soon_threadsafe": lambda self, f: calls.append("loop") or f()})()
    key = app.start_stop_key(device, loop, ask)  # type: ignore[arg-type]
    assert key is not None
    for call in (key._on_press, key._on_hold, key._on_tap):
        assert call
        call()
    connected[0] = False
    assert key._on_hold
    key._on_hold()
    assert calls == [
        "loop",
        "pre_listen",
        "loop",
        "TalkWanted",
        "loop",
        "drop tap",
        "loop",
        "TalkWanted",
        "drop not connected",
    ]


def test_owner_key_check_sequence_replayed():
    """The owner's real keyboard (key-check): Ctrl held across three Copilot presses; no event is injected. StopKey does
    not dedup: three presses are three stops (the link and the database ignore a stop that is already on)."""
    key, _ = keys(ctrl=True)  # GetAsyncKeyState(VK_CONTROL) sees Ctrl down at each F23
    events = [(LCONTROL, True), *PRESS * 3, (LCONTROL, False)]
    assert stops(key, events).count(True) == 3
    assert not posted(key)  # no press, no tap, no mask: the stop's chord is not the voice key


def test_ctrl_copilot_passes_through_the_hook_and_stops():
    stopped = threading.Event()
    key, _ = keys(ctrl=True)
    key._on_stop = stopped.set
    assert [hook(key, vk, down) for vk, down in [(LCONTROL, True), *PRESS]] == [NEXT] * 7
    assert stopped.wait(5)


def test_a_tap_is_swallowed_and_its_lwin_up_masked():
    press, tap = object(), object()
    key, _ = keys(ctrl=False, on_press=press, on_tap=tap)
    assert [hook(key, vk, down) for vk, down in PRESS] == [NEXT, NEXT, 1, 1, NEXT, 1]
    assert posted(key) == [press, tap, key._mask]


def test_a_hold_at_400_ms_posts_on_hold_once():
    press, hold, tap = object(), object(), object()
    key, clock = keys(ctrl=False, on_press=press, on_hold=hold, on_tap=tap)
    assert [hook(key, vk, down) for vk, down in PRESS[:3]] == [NEXT, NEXT, 1]
    clock.ms = 1399
    assert key.tick() is True  # still waiting
    assert hook(key, VK_F23, True) == 1  # auto-repeat
    clock.ms = 1400
    assert key.tick() is False  # held: the ticker ends
    clock.ms = 2000
    assert key.tick() is False
    assert [hook(key, vk, down) for vk, down in PRESS[3:]] == [1, NEXT, 1]
    assert posted(key) == [press, hold, key._mask]  # no tap after a hold


def test_a_blocked_mask_says_the_win_key_may_be_stuck(monkeypatch, caplog):
    from clark.device import stopkey

    def blocked(*events):
        raise OSError("SendInput was blocked")

    monkeypatch.setattr(stopkey, "_send", blocked)
    key, _ = keys(ctrl=False)
    key._mask()
    assert "Win key may be stuck: press Win once" in caplog.text


def test_injected_events_never_reach_the_rules():
    """Clark's own input, the mask's LWin up included, is never a press and never masked: it cannot loop."""
    key, _ = keys(ctrl=False)
    assert [hook(key, vk, down, injected=True) for vk, down in PRESS] == [NEXT] * 6
    assert not key._rules.waiting and not posted(key)
    for vk, down in PRESS[:5]:  # a physical tap, up to its LShift up
        hook(key, vk, down)
    assert hook(key, LWIN, False, injected=True) == NEXT  # an injected LWin up does not take the mask
    assert hook(key, LWIN, False) == 1  # the physical one does


def test_every_other_key_passes_during_a_press():
    key, _ = keys(ctrl=False)
    for vk, down in PRESS[:3]:
        hook(key, vk, down)
    for vk in (0x41, 0x0D, LCONTROL, RCONTROL, 0x87):  # A, Enter, Ctrl, F24
        assert hook(key, vk, True) == hook(key, vk, False) == NEXT
    assert key._rules.waiting


def test_after_a_control_hold_a_still_held_f23_passes_to_its_up():
    """While a hold is on its hook (called first) drops LWin and LShift: this hook sees at most F23 (a take-back key
    still held after the hold ends), which passes with its repeats and its up."""
    key, _ = keys(ctrl=False)
    assert [hook(key, VK_F23, True) for _ in range(3)] == [NEXT] * 3  # typematic repeat repeats only F23
    assert [hook(key, vk, False) for vk in (VK_F23, LSHIFT, LWIN)] == [NEXT] * 3
    assert not posted(key)
