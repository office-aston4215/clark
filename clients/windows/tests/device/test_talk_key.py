"""The Prototype's `CopilotKeyRulesTests` (clients/windows/Clark.Device.Tests), ported: Ctrl takes the place of
`controlActive` (a control hold's own hook drops the chord before this one, so the rules never see it)."""

from clark.device.talk_key import COPILOT_HOLD_MS, KeyDecision, TalkKeyRules
from clark.screen.hold import LSHIFT, LWIN, VK_F23

PASS, SWALLOW, TAP, HOLD, MASK = (
    KeyDecision.PASS,
    KeyDecision.SWALLOW,
    KeyDecision.TAP,
    KeyDecision.HOLD,
    KeyDecision.MASK,
)


def press(r: TalkKeyRules, at: int, ctrl: bool = False) -> KeyDecision:
    """LWin and LShift go down (they pass: nothing knows yet that F23 follows), then F23 at `at`."""
    assert r.on_key(LWIN, False, False, False, ctrl, at) is PASS
    assert r.on_key(LSHIFT, False, True, False, ctrl, at) is PASS
    return r.on_key(VK_F23, False, True, True, ctrl, at)


def test_short_press_is_a_tap():
    r = TalkKeyRules()
    assert press(r, 1000) is SWALLOW and r.waiting
    assert r.on_tick(1100) is PASS
    assert r.on_key(VK_F23, True, True, True, False, 1150) is TAP and not r.waiting
    assert r.on_tick(1500) is PASS  # released: no hold later


def test_hold_fires_once_at_400_ms_and_its_up_is_swallowed():
    assert COPILOT_HOLD_MS == 400
    r = TalkKeyRules()
    assert press(r, 1000) is SWALLOW
    assert r.on_tick(1399) is PASS
    assert r.on_key(VK_F23, False, True, True, False, 1300) is SWALLOW  # auto-repeat
    assert r.on_tick(1400) is HOLD and not r.waiting
    assert r.on_tick(1450) is PASS
    assert r.on_key(VK_F23, False, True, True, False, 1500) is SWALLOW  # auto-repeat after the hold
    assert r.on_key(VK_F23, True, True, True, False, 2000) is SWALLOW


def test_with_ctrl_held_every_event_passes():
    """Ctrl + Copilot is the stop: the chord passes as before this hook dropped anything."""
    r = TalkKeyRules()
    assert press(r, 1000, ctrl=True) is PASS and not r.waiting
    assert r.on_tick(1500) is PASS
    assert r.on_key(VK_F23, False, True, True, True, 1550) is PASS  # auto-repeat
    assert r.on_key(VK_F23, True, True, True, True, 1600) is PASS
    assert r.on_key(LSHIFT, True, True, True, True, 1600) is PASS
    assert r.on_key(LWIN, True, True, False, True, 1600) is PASS  # no mask: the system saw the whole chord


def test_a_passed_down_stays_passed_to_its_up():
    """The Prototype's take-back key still held after control ends: a control hold's hook dropped LWin and LShift, so
    this hook's modifiers lack them; F23's repeats pass after the hold, Ctrl released or not, and its up passes."""
    r = TalkKeyRules()
    assert r.on_key(VK_F23, False, False, False, False, 1000) is PASS  # an auto-repeat after the hold ended
    assert r.on_key(VK_F23, False, True, True, False, 1500) is PASS  # passed: stays passed though both are down now
    assert r.on_tick(2000) is PASS
    assert r.on_key(VK_F23, True, True, True, False, 2100) is PASS
    assert r.on_key(LSHIFT, True, True, True, False, 2100) is PASS
    assert r.on_key(LWIN, True, True, False, False, 2100) is PASS
    # the next press is a voice press again
    assert press(r, 3000) is SWALLOW
    assert r.on_key(VK_F23, True, True, True, False, 3100) is TAP


def test_a_passed_f23_whose_up_never_came_does_not_block_the_next_press():
    """After a take-back hold.py drops the F23 up whose repeats passed here: the next press's LWin down clears it."""
    r = TalkKeyRules()
    assert r.on_key(VK_F23, False, False, False, False, 1000) is PASS  # a take-back key's repeat
    assert r.on_key(VK_F23, False, False, False, False, 1050) is PASS  # its own repeats still pass
    # no F23 up arrives; the owner's next Copilot press
    assert press(r, 3000) is SWALLOW
    assert r.on_tick(3400) is HOLD
    assert r.on_key(VK_F23, True, True, True, False, 3500) is SWALLOW


def test_ctrl_released_during_a_passed_press_does_not_make_it_a_press():
    r = TalkKeyRules()
    assert press(r, 1000, ctrl=True) is PASS
    assert r.on_key(VK_F23, False, True, True, False, 1500) is PASS  # Ctrl up, F23 still repeating
    assert r.on_tick(2000) is PASS and not r.waiting


def test_f23_without_both_modifiers_passes():
    for lwin, lshift in ((False, False), (True, False), (False, True)):
        r = TalkKeyRules()  # fresh each time: after a passed down, every repeat passes whatever is held
        assert r.on_key(VK_F23, False, lwin, lshift, False, 1000) is PASS and not r.waiting
        assert r.on_tick(2000) is PASS
        assert r.on_key(VK_F23, True, lwin, lshift, False, 2000) is PASS


def test_lwin_up_after_the_chord_is_masked_once():
    r = TalkKeyRules()
    press(r, 1000)
    r.on_key(VK_F23, True, True, True, False, 1100)
    assert r.on_key(LSHIFT, True, True, True, False, 1100) is PASS  # a Shift up alone opens nothing
    assert r.on_key(LWIN, True, True, False, False, 1100) is MASK
    # a later plain Win press is the owner's own
    assert r.on_key(LWIN, False, False, False, False, 3000) is PASS
    assert r.on_key(LWIN, True, True, False, False, 3100) is PASS


def test_other_keys_pass():
    r = TalkKeyRules()
    press(r, 1000)
    for vk in (0x41, 0x0D, 0xA2, 0x87):  # A, Enter, LCtrl, F24
        assert r.on_key(vk, False, True, True, False, 1100) is PASS
        assert r.on_key(vk, True, True, True, False, 1100) is PASS
    assert r.waiting
