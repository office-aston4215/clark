"""Liveness polling and the owner-input hooks; the Win32 reads are injected."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from clark.device import liveness
from clark.screen import notice

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


async def run_watch(monkeypatch, polls: int, app, power, inputs) -> list[dict]:
    """`watch` for `polls` rounds with each read replaced by the next item of its list."""
    seen, left = [], [polls]
    monkeypatch.setattr(liveness, "foreground_app", lambda: app.pop(0))
    monkeypatch.setattr(liveness, "battery", lambda: power.pop(0))
    owner = notice.OwnerInput()
    monkeypatch.setattr(owner, "last", lambda: inputs.pop(0))

    async def sleep(seconds):
        assert seconds == liveness.LIVENESS_POLL_SECONDS
        left[0] -= 1
        if not left[0]:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await liveness.watch(seen.append, owner, sleep=sleep)
    return seen


async def test_input_reported_once_a_minute(monkeypatch):
    gap = timedelta(seconds=liveness.INPUT_REPORT_SECONDS)
    inputs = [T0, T0 + gap / 2, T0 + gap, T0 + gap * 2 - timedelta(seconds=1)]
    seen = await run_watch(monkeypatch, 4, ["a.exe"] * 4, [50] * 4, inputs)
    assert [u.get("last_input_at") for u in seen] == [T0, None, T0 + gap, None]


async def test_unreadable_input_is_not_reported(monkeypatch):
    seen = await run_watch(monkeypatch, 1, ["a.exe"], [50], [None])
    assert seen == [{"foreground_app": "a.exe", "battery": 50}]


async def test_foreground_change_updates(monkeypatch):
    seen = await run_watch(monkeypatch, 3, ["chrome.exe", "chrome.exe", None], [80] * 3, [T0] * 3)
    assert [u["foreground_app"] for u in seen] == ["chrome.exe", "chrome.exe", None]  # device.update drops the repeat


@pytest.mark.parametrize(("percent", "expected"), [(255, None), (0, 0), (87, 87)])
def test_battery_unknown_is_none(monkeypatch, percent, expected):
    monkeypatch.setattr(liveness, "_power_percent", lambda: percent)
    assert liveness.battery() == expected


def test_hook_flags_decide_injected():
    assert liveness.keyboard_injected(0x10) and not liveness.keyboard_injected(0x80)  # LLKHF_INJECTED; UP is not
    assert liveness.mouse_injected(0x01) and liveness.mouse_injected(0x03) and not liveness.mouse_injected(0)


async def test_a_failing_read_skips_the_poll_and_watch_survives(monkeypatch, caplog):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("odd session")
        return "a.exe"

    monkeypatch.setattr(liveness, "foreground_app", flaky)
    monkeypatch.setattr(liveness, "battery", lambda: 50)
    owner = notice.OwnerInput()
    monkeypatch.setattr(owner, "last", lambda: None)
    seen, left = [], [2]

    async def sleep(_):
        left[0] -= 1
        if not left[0]:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await liveness.watch(seen.append, owner, sleep=sleep)
    assert seen == [{"foreground_app": "a.exe", "battery": 50}]  # the first poll was skipped
    assert "liveness" in caplog.text


def test_start_input_hooks_returns_them_and_survives_a_failure(monkeypatch):
    from clark.device import __main__ as app

    class Hooks:
        started = False

        def __init__(self, owner):
            pass

        def start(self):
            self.started = True

    monkeypatch.setattr(liveness, "InputHooks", Hooks)
    hooks = app.start_input_hooks(notice.OwnerInput())
    assert hooks is not None and hooks.started

    class Broken(Hooks):
        def start(self):
            raise OSError("no hook")

    monkeypatch.setattr(liveness, "InputHooks", Broken)
    assert app.start_input_hooks(notice.OwnerInput()) is None


def test_foreground_app_skips_clarks_own_windows(monkeypatch):
    import os

    def read(pid):
        raise AssertionError("Clark's own window is skipped before its image is read")

    monkeypatch.setattr(liveness.win32.user32(), "GetForegroundWindow", lambda: 1, raising=False)
    monkeypatch.setattr(liveness.win32, "window_pid", lambda hwnd: os.getpid())  # a Clark toast or overlay is in front
    monkeypatch.setattr(liveness.win32, "image_name", read)
    assert liveness.foreground_app() is None
