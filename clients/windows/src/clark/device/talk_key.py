"""The Copilot key held opens a voice conversation (D-DZ): the Clark Prototype's `CopilotKeyRules`, ported.

The Copilot key arrives as LWin+LShift+F23. An F23 down with LWin and LShift held and no Ctrl is a press: it, its
auto-repeats and its up are swallowed, and the LWin up after it is masked (the LWin down went through before anything
knew F23 followed; its up alone would open Start). Held `COPILOT_HOLD_MS` while still down it is a hold (at that
moment, not at the release); released before that it is a tap. With Ctrl held it is the stop (`stopkey.py`) and passes.
An F23 down that passed stays passed to its up: during a control hold the hold's own hook drops LWin and LShift before
this one sees them, so a take-back key still held after the hold ends passes and never becomes a press.

Pure and not thread-safe: the caller serializes `on_key` and `on_tick`.
"""

from enum import Enum

from clark.screen.hold import LWIN, VK_F23

COPILOT_HOLD_MS = 400  # the Prototype's


class KeyDecision(Enum):
    """PASS: let it through. SWALLOW: drop it. TAP / HOLD: drop it and act. MASK: drop this LWin up and send VK_MASK
    down/up and an LWin up."""

    PASS = "pass"
    SWALLOW = "swallow"
    TAP = "tap"
    HOLD = "hold"
    MASK = "mask"


# ponytail: state comes from the events only: a lost F23 up leaves a press down (the next down is taken as a repeat
# until an F23 up arrives). Seed from GetAsyncKeyState if the owner hits it.
class TalkKeyRules:
    def __init__(self) -> None:
        self._pressed = self._held = self._mask_win = self._passed = False
        self._pressed_at = 0

    def on_key(self, vk: int, up: bool, lwin: bool, lshift: bool, ctrl: bool, now_ms: int) -> KeyDecision:
        if vk == LWIN and up and self._mask_win:
            self._mask_win = False
            return KeyDecision.MASK
        if vk == LWIN and not up:
            # Unlike the Prototype: a fresh LWin down starts a new chord. hold.py drops the up of a take-back F23 whose
            # repeats passed here; typematic repeat repeats only F23, so no LWin down lands inside a held key's repeats.
            self._passed = False
        if vk != VK_F23:
            return KeyDecision.PASS  # a Shift up alone opens nothing; swallowing it would leave Shift down
        if up:
            self._passed = False
            if not self._pressed:
                return KeyDecision.PASS
            self._pressed = False  # the system never saw this press's down: its up is ours too
            return KeyDecision.SWALLOW if self._held else KeyDecision.TAP
        if self._pressed:
            return KeyDecision.SWALLOW  # auto-repeat
        if self._passed or ctrl or not lwin or not lshift:
            self._passed = True  # its repeats and its up pass too
            return KeyDecision.PASS
        self._pressed, self._held, self._mask_win, self._pressed_at = True, False, True, now_ms
        return KeyDecision.SWALLOW

    def on_tick(self, now_ms: int) -> KeyDecision:
        """`HOLD` once, at `COPILOT_HOLD_MS` of a press still down; otherwise `PASS` (nothing to do)."""
        if not self.waiting or now_ms - self._pressed_at < COPILOT_HOLD_MS:
            return KeyDecision.PASS
        self._held = True
        return KeyDecision.HOLD

    @property
    def waiting(self) -> bool:
        """A press is down and not yet a hold: the hook ticks until it is released or held."""
        return self._pressed and not self._held
