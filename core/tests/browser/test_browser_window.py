"""Clark's browser with its real window, through the Agent's tools and the socket. Needs the owner's desktop and the
internet: CLARK_SCREEN_TESTS=1."""

import asyncio
import ctypes
import ctypes.wintypes as win
import threading
import time

import pytest

from clark.agent.tools import browser as bt
from clark.browser import server
from clark.browser.chrome import GWL_EXSTYLE, WS_EX_TOOLWINDOW
from clark.browser.engine import Engine
from clark.common import config

pytestmark = pytest.mark.screen
user32 = ctypes.windll.user32
user32.IsWindowVisible.argtypes = [win.HWND]
user32.GetWindowLongW.argtypes = [win.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [win.HWND, ctypes.c_uint]
GW_OWNER, WS_EX_APPWINDOW = 4, 0x40000


def buttons(pid: int) -> list[int]:
    """The windows of process `pid` the shell gives a taskbar button, by the shell's own rule."""
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, win.HWND, win.LPARAM)
    def each(window: int, _: int) -> bool:
        whose = win.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(whose))
        style, owner = user32.GetWindowLongW(window, GWL_EXSTYLE), user32.GetWindow(window, GW_OWNER)
        if (
            whose.value == pid
            and user32.IsWindowVisible(window)
            and not style & WS_EX_TOOLWINDOW
            and (not owner or style & WS_EX_APPWINDOW)
        ):
            found.append(window)
        return True

    user32.EnumWindows(each, 0)
    return found


async def test_the_window_stays_out_of_the_way_until_the_owner_is_needed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "control_key", lambda: "k")

    async def audit(*a, **kw):
        pass

    monkeypatch.setattr(bt, "audit", audit)
    ctx = type("Ctx", (), {"db": None})()
    tools = {t.name: t.handler for t in bt.browser_tools({"slug": "a", "permissions": {"browser": True}}, ctx)}
    engine, stopped = Engine(tmp_path), asyncio.Event()

    async def state() -> str:
        page = engine.tabs["a"].current
        s = await engine.chrome.context.new_cdp_session(page)
        b = (await s.send("Browser.getWindowForTarget"))["bounds"]
        return "away" if b["left"] <= -10000 and b["windowState"] == "normal" else f"{b['left']},{b['top']}"

    async with server.listen(server.BrowserServer(engine, stopped), "127.0.0.1", 0) as srv:
        monkeypatch.setattr(bt, "BROWSER_PORT", srv.sockets[0].getsockname()[1])
        try:
            r = await tools["browser_open"]({"url": "https://example.com/"})
            assert r.ok and "Example Domain" in r.text, r.text
            assert await state() == "away"
            assert (
                engine.chrome.pid and buttons(engine.chrome.pid) == []
            )  # no blank Chrome window in the owner's taskbar
            mine, taken, done = user32.GetForegroundWindow(), [], threading.Event()

            def watch():
                while not done.is_set():
                    if user32.GetForegroundWindow() != mine:
                        taken.append(time.monotonic())
                    time.sleep(0.01)

            threading.Thread(target=watch, daemon=True).start()
            assert (await tools["browser_open"]({"url": "https://example.org/", "new_tab": True})).ok
            assert (await tools["browser_read"]({})).ok and (await tools["browser_key"]({"key": "Tab"})).ok
            await engine.run("a", "screenshot", {})
            done.set()
            assert taken == [] and await state() == "away"  # the owner's focus never moved
            assert (
                buttons(engine.chrome.pid) == []
            )  # a tab of its own opened a window: that one is out of the taskbar too

            waiting = asyncio.create_task(tools["browser_owner"]({"minutes": 1}))
            await asyncio.sleep(2)
            assert await state() == "80,60"  # in front of the owner
            assert buttons(engine.chrome.pid) != []  # their own step: the window is theirs to find again
            await engine.tabs["a"].current.goto("https://example.com/")
            assert (await waiting).ok
            assert await state() == "away"
            assert buttons(engine.chrome.pid) == []
        finally:
            await engine.close()
