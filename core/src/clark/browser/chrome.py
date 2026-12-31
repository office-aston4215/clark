"""The one Chrome (else Edge) of Clark's browser: its start with the owner's profile, its end, its window and its tabs.
Which Agent a tab belongs to is the engine's matter."""

import asyncio
import contextlib
import ctypes
import ctypes.wintypes as win
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError

from clark.browser.answers import Refused
from clark.browser.proxy import Proxy

log = logging.getLogger(__name__)

CHANNELS = ("chrome", "msedge")
# a window off the screen stays a visible one: its page runs as it does before the owner
SWITCHES = (
    "--remote-debugging-pipe",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-blink-features=AutomationControlled",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
)
ACT_SECONDS = 10  # what Playwright waits for an element or an event
AWAY = {"left": -32000, "top": -32000, "width": 1280, "height": 900}  # Chrome puts it at -16384, as far as it goes
HERE = {"left": 80, "top": 60, "width": 1280, "height": 900}
GWL_EXSTYLE, WS_EX_TOOLWINDOW = -20, 0x80  # a tool window has no taskbar button and no Alt+Tab entry


def viewer(settings: Path) -> None:
    """Chrome's PDF viewer on, as in any Chrome: a profile from before kept PDFs as downloads, and showed no plugins."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        prefs = json.loads(settings.read_text(encoding="utf-8"))
        if prefs.get("plugins", {}).pop("always_open_pdf_externally", None) is not None:
            settings.write_text(json.dumps(prefs), encoding="utf-8")


def taskbar(pid: int, shown: bool) -> None:
    """Puts the windows of Chrome's process `pid` in the owner's taskbar and Alt+Tab, or takes them out: off the screen
    one would stand there as a Chrome window with nothing in it. It stays an ordinary visible window of its own size, so
    the page sees no change (`visibilityState` stays "visible"): only the shell is told to leave it alone. `pid` 0 (the
    process is not known) does nothing."""
    user32 = ctypes.windll.user32  # pyright: ignore[reportAttributeAccessIssue] - Windows only, as all of Clark
    user32.IsWindowVisible.argtypes = [win.HWND]
    user32.GetWindowLongW.argtypes = [win.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [win.HWND, ctypes.c_int, ctypes.c_long]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, win.HWND, win.LPARAM)
    def each(window: int, _: int) -> bool:
        whose = win.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(whose))
        if whose.value == pid and user32.IsWindowVisible(window):
            style = user32.GetWindowLongW(window, GWL_EXSTYLE)
            user32.SetWindowLongW(window, GWL_EXSTYLE, style & ~WS_EX_TOOLWINDOW if shown else style | WS_EX_TOOLWINDOW)
        return True

    user32.EnumWindows(each, 0)


async def chrome_pid(context: BrowserContext) -> int:
    """Chrome's own process, to find its windows by; 0 when it does not answer."""
    with contextlib.suppress(PlaywrightError, AttributeError):
        session = await context.browser.new_browser_cdp_session()  # pyright: ignore[reportOptionalMemberAccess]
        try:
            info = await session.send("SystemInfo.getProcessInfo")  # the browser target alone answers this
            return next((p["id"] for p in info["processInfo"] if p["type"] == "browser"), 0)
        finally:
            with contextlib.suppress(PlaywrightError):
                await session.detach()
    return 0


class Chrome:
    def __init__(self, profile: Path, *, headless: bool, public: Callable[[str], bool], ended: Callable[[], None]):
        """`ended`: Chrome is gone, and every tab with it. `headless` is for the tests."""
        self.profile, self.headless, self.ended = profile, headless, ended
        self.context: BrowserContext | None = None
        self.pid = 0  # Chrome's process, while it runs: its windows are kept out of the owner's taskbar
        self.proxy = Proxy(public)  # the engine checks what a tool opens and reads; this, what the page sends
        self._playwright: Playwright | None = None
        self._starting, self._opening = asyncio.Lock(), asyncio.Lock()
        self._jobs: set[asyncio.Future] = set()

    def job(self, coro: Awaitable) -> asyncio.Future:
        job = asyncio.ensure_future(coro)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return job

    async def running(self) -> BrowserContext:
        # shielded: a start cut short by a cancelled call would leave a Chrome that holds the profile
        return self.context or await asyncio.shield(self.job(self._start()))

    async def _start(self) -> BrowserContext:
        async with self._starting:
            if self.context is not None:
                return self.context
            if self._playwright is None:
                self._playwright = await async_playwright().start()
            way_out = self.proxy.start()
            for channel in CHANNELS:
                folder = self.profile / channel
                viewer(folder / "Default" / "Preferences")
                try:
                    context = await self._playwright.chromium.launch_persistent_context(
                        folder,
                        channel=channel,
                        no_viewport=True,
                        accept_downloads=True,
                        ignore_default_args=True,  # Playwright's own switches, `--enable-automation` among them
                        args=[
                            f"--user-data-dir={folder}",
                            *SWITCHES,
                            *way_out,
                            *(["--headless"] if self.headless else []),
                            f"--window-position={AWAY['left']},{AWAY['top']}",
                            f"--window-size={AWAY['width']},{AWAY['height']}",
                        ],
                    )
                except PlaywrightError as e:
                    if "is not found" in e.message:  # this channel is not installed
                        continue
                    await self._stop()  # it may be Playwright's own process that ended
                    log.error("browser: %s did not start: %s", channel, e.message.splitlines()[0])
                    raise Refused(
                        "The browser did not start; details are in the browser process's log.", "browser_unavailable"
                    ) from None
                context.on("close", self._closed)
                context.set_default_timeout(ACT_SECONDS * 1000)
                self.context = context  # before any wait: `_closed` must find it, or a dead one would stay
                pid = await chrome_pid(context)
                if self.context is context:
                    self.pid = pid
                if context.pages:
                    await self.window(context.pages[0], away=True)
                log.info("browser: %s started", channel)
                return context
            raise Refused("Neither Chrome nor Edge is installed on the Main Computer.", "browser_unavailable")

    def _closed(self, context: BrowserContext | None) -> None:
        """The owner closed the window, or Chrome ended: the next operation starts it again."""
        if context is not None and self.context is context:
            log.info("browser: closed")
            self.context, self.pid = None, 0
            self.ended()

    async def check(self) -> None:
        """When Playwright's own process ended, Chrome did with it and no event tells so: asked after an operation found
        its page closed, and while one only waits. The next operation starts both again."""
        if (context := self.context) is None:
            return
        try:
            await context.cookies("http://localhost")  # any question will do
        except PlaywrightError:
            if self.context is context:
                self._closed(context)
                await self._stop()

    async def _stop(self) -> None:
        playwright, self._playwright = self._playwright, None
        if playwright is not None:
            await playwright.stop()

    async def close(self) -> None:
        if self.context is not None:
            with contextlib.suppress(PlaywrightError):
                await self.context.close()
        await self._stop()
        await self.proxy.close()

    async def window(self, page: Page, away: bool) -> None:
        """Off the screen and out of the taskbar, or in front of the owner and in it."""
        if self.headless:
            return
        taskbar(self.pid, shown=not away)
        with contextlib.suppress(PlaywrightError):  # the page may just have closed
            session = await page.context.new_cdp_session(page)
            try:
                window = (await session.send("Browser.getWindowForTarget"))["windowId"]
                if (await session.send("Browser.getWindowBounds", {"windowId": window}))["bounds"][
                    "windowState"
                ] != "normal":
                    await session.send(
                        "Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "normal"}}
                    )
                await session.send("Browser.setWindowBounds", {"windowId": window, "bounds": AWAY if away else HERE})
            finally:
                await session.detach()

    async def new_tab(self) -> Page:
        context = await self.running()
        if self.headless or not context.pages:
            return await context.new_page()
        async with self._opening:  # in the background: `new_page` would bring the window up
            mark = f"about:blank#{secrets.token_hex(8)}"
            session = await context.new_cdp_session(context.pages[0])
            try:
                async with context.expect_page(lambda p: p.url == mark) as opened:
                    await session.send("Target.createTarget", {"url": mark, "background": True})
                return await opened.value
            finally:
                with contextlib.suppress(PlaywrightError):
                    await session.detach()
