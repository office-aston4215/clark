"""Owner-run walk-through of the presence and safety layer on the real desktop (`scripts\\pc-control-check.cmd`):
notice, border, input hold with take-back, PIP stash and screenshot. One PASS/FAIL line per step with its time.
The hold also ends by itself after `HOLD_CHECK_SECONDS`, so the owner is never locked out by this check."""

import asyncio
import ctypes
import io
import sys
import threading
import time
from ctypes import wintypes

from PIL import Image

from clark.common.runtime import DATA_ROOT
from clark.screen import capture, desktop, hold, notice, pip, win32

HOLD_CHECK_SECONDS = 10  # this walk-through only; a real hold has no time limit (D-Z)
BORDER_CHECK_SECONDS = 10
OUT = DATA_ROOT / "runtime"
failed: list[str] = []


def ask(question: str) -> bool:
    return input(f"{question} (y/n) ").strip().lower().startswith("y")


def report(name: str, ok: bool | None, started: float, detail: str = "") -> None:
    verdict = {True: "PASS", False: "FAIL", None: "SKIP"}[ok]
    print(f"{verdict} {name} ({(time.monotonic() - started) * 1000:.0f} ms) {detail}".rstrip(), flush=True)
    if ok is False:
        failed.append(name)


def check_in_use() -> None:
    t = time.monotonic()
    report("in use (screen on, unlocked)", notice.in_use(notice.OwnerInput()), t)


def check_notice() -> None:
    input("\nNext: the notice toast for 3 s. Press Enter, then watch the screen.")
    t = time.monotonic()
    asyncio.run(notice.notice())
    report("notice", ask("Did the toast 'Clark ... 3 ...' show?"), t)


WHITE = 0x00FFFFFF  # COLORREF


class Backdrop(notice.Border):
    """A plain white click-through window over each whole monitor, shown before the border so the border (topmost,
    made later) lies above it: the thin red line is visible on any screen content. This check only."""

    def _rects(self, rect, dpi):
        return [rect]

    def _make(self, rect):
        return notice.window(notice._register("ClarkCheckBackdrop", WHITE), rect)


def _strips_measured(border: notice.Border) -> tuple[bool, str]:
    """Each strip's rectangle in physical pixels, whether Windows has it visible, and whether it is as thin as its
    monitor's DPI says (`BORDER_DIP` logical pixels)."""
    lines, ok = [], bool(border.hwnds)
    visible = win32.user32().IsWindowVisible
    with capture.physical_pixels():
        monitors = notice._monitors()
        for h in border.hwnds:
            rect, shown = pip._rect(h), bool(visible(h))
            want = next(
                (
                    notice.thickness(dpi)
                    for (l, t, r, b), dpi in monitors
                    if rect and l <= rect[0] < r and t <= rect[1] < b
                ),
                None,
            )
            thin = rect is not None and want in (rect[2] - rect[0], rect[3] - rect[1])
            ok = ok and shown and thin
            lines.append(f"  strip {rect} visible={shown} expected {want} px thick")
    print("  monitors (rect, dpi): " + ", ".join(map(str, monitors)), flush=True)
    print("\n".join(lines), flush=True)
    return ok, f"{len(border.hwnds)} strips"


def check_border() -> None:
    input(f"\nNext: a white screen with a thin red border on every edge for {BORDER_CHECK_SECONDS} s. Press Enter.")
    t = time.monotonic()
    with Backdrop(), notice.Border() as border:
        time.sleep(1)
        measured, detail = _strips_measured(border)
        jpeg, _ = capture.screenshot()
        (OUT / "pc-control-border.jpg").write_bytes(jpeg)
        time.sleep(BORDER_CHECK_SECONDS - 1)
    report("border strips up and visible (measured)", measured, t, detail)
    report("border shown and hidden", ask("Was the red border on every edge of every screen, and is it gone now?"), t)
    report(
        "border left out of screenshots",
        ask(f"Open {OUT / 'pc-control-border.jpg'}: is it free of the red border?"),
        time.monotonic(),
    )


def _injected_move_passes() -> bool:
    """Moves the pointer with SendInput (as Clark does) while the hold is on: it must arrive."""
    with capture.physical_pixels():
        w, h = capture.monitors()[0][2:]  # primary: its left and top are 0
        x, y = w // 2, h // 2
        ax, ay = desktop._abs(x, y)
        desktop._send(desktop._mouse(desktop.MOVE | desktop.ABSOLUTE | desktop.VIRTUALDESK, ax, ay))
        time.sleep(0.2)
        pt = wintypes.POINT()
        if not win32.user32().GetCursorPos(ctypes.byref(pt)):
            raise ctypes.WinError(ctypes.get_last_error())
        return abs(pt.x - x) <= 2 and abs(pt.y - y) <= 2


def check_hold() -> None:
    input(
        f"\nNext: your mouse and keyboard are held for up to {HOLD_CHECK_SECONDS} s. Open a long page first. "
        "Click, type, turn the mouse wheel, scroll and zoom with two fingers on the touchpad, use the pen (nothing "
        "should happen), then press the Copilot key to take back. Press Enter to start."
    )
    taken = threading.Event()
    h = hold.Hold()
    t = time.monotonic()
    try:
        h.start(taken.set)
        injected = _injected_move_passes()
        took = taken.wait(HOLD_CHECK_SECONDS)
    finally:
        h.stop()
    report("hold passes Clark's injected input", injected, t)
    report("Copilot key takes back", took, t, "" if took else f"no take-back in {HOLD_CHECK_SECONDS} s")
    report("hold drops your input", ask("While held, did your mouse and keys do nothing?"), time.monotonic())
    report("hold drops scrolling", ask("Did the page stay still for the wheel and for two fingers?"), time.monotonic())
    report("hold drops the pen and touch", ask("Did the pen and the touch screen do nothing?"), time.monotonic())
    report(
        "Copilot key reaches nothing else",
        ask("After the take-back, did neither Start nor Copilot open?"),
        time.monotonic(),
    )


def check_pip() -> None:
    input("\nNext: PIP. Open a video in picture-in-picture in Chrome or Edge (or skip), then press Enter.")
    t = time.monotonic()
    stashed = pip.stash()
    if not stashed:
        report("PIP stash and restore", None, t, "no PIP window open")
        return
    time.sleep(3)
    gone = ask("Did the PIP window leave the screen?")
    pip.restore(stashed)
    time.sleep(0.5)  # a window moved across monitors of different scale may resize itself once
    with capture.physical_pixels():  # stash recorded physical rects: compare in the same pixels
        now = [pip._rect(s.hwnd) for s in stashed]
    exact = all(r == s.rect for r, s in zip(now, stashed, strict=True))
    if not exact:
        for r, s in zip(now, stashed, strict=True):
            print(f"  window {s.hwnd:#x}: stashed {s.rect}, now {r}", flush=True)
    report("PIP stash and restore", gone and exact, t, f"{len(stashed)} window(s), rects {'exact' if exact else 'off'}")


def check_screenshot() -> None:
    t = time.monotonic()
    jpeg, cap = capture.screenshot()
    scale = cap.scale
    path = OUT / "pc-control-check.jpg"
    path.write_bytes(jpeg)
    width = Image.open(io.BytesIO(jpeg)).width
    report(
        "screenshot",
        jpeg.startswith(b"\xff\xd8\xff") and width <= 1280,
        t,
        f"{width} px wide, scale {scale:.3f}, {path}",
    )


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for step in (check_in_use, check_notice, check_border, check_hold, check_pip, check_screenshot):
        try:
            step()
        except Exception as e:  # noqa: BLE001 - one broken step must not hide the rest
            report(step.__name__, False, time.monotonic(), repr(e))
    print("\nAll steps passed." if not failed else f"\nFailed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
