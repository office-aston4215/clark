"""Agents' tabs on the Browser page of the Clark app (D-GD, board W-45): this process is a peer of the app's overlay
channel (`clark.device.overlay`: the handshake, one JSON object per line). It sends

- `{"type": "browser"}` once, then `{"type": "tabs", "tabs": [{"id", "agent", "title", "url", "step"}]}` on each change;
  `step`: what the owner must do there now (null: nothing)
- `{"type": "frame", "tab", "jpeg"}`: a picture of the one tab the app watches, only as fast as the app takes them
- `{"type": "signin", "tab", "site", "user", "password"}`: the owner signed in there by hand (`user` null: not seen);
  the app
  asks whether to save it (board W-45b)

and the app sends `watch` (`tab` or null, `ratio` = height by width of its place), `act` (`act`: back, forward, reload,
close or go with `url`), `mouse` (`kind`, `x` and `y` from 0 to 1, `button`, `clicks`, `dx`, `dy`), `key` (Playwright's
name), `text`, and `compose` (what an IME still changes). The pictures and what the owner types go between the owner's
app and the page only: never to a model, a tool result or the log."""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Page
from playwright.async_api import Error as PlaywrightError

from clark.browser.answers import Refused
from clark.browser.engine import Engine

log = logging.getLogger(__name__)

RETRY_SECONDS, LOOK_SECONDS, TYPED_SECONDS, INPUT_SECONDS = 3, 0.5, 2, 5
WIDTH = 1280  # as the window; only the height follows the app, so a page keeps its layout
QUEUED = 50  # inputs that wait on a busy page; more pointer moves are dropped

SIGN_IN_SECONDS = 600  # a two-step prompt may lie between the password and the site

# The fields of a sign-in, as BrowserTabs.kt's own copy. One that showed its password (type=text then) stays one.
FIELDS = """const seen = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const all = [...document.querySelectorAll('input')].filter(seen);
const code = (e) => /one-time-code/.test(e.autocomplete) || /otp|passcode|verif|token|captcha/i.test(e.name + ' ' + e.id);
const shown = (e) => /(current|new)-password/.test(e.autocomplete) || /passw|pwd|\\bpw\\b/i.test(e.name + ' ' + e.id);
for (const e of all) if (e.type === 'password' || (e.type === 'text' && shown(e))) e.setAttribute('data-clark-password', '');
const secret = all.filter((e) => e.hasAttribute('data-clark-password') && !code(e));"""
# What is typed now: [user, password], each null when there is none. What Clark typed itself is stored already; of an
# old and a new password the last counts.
TYPED = f"""() => {{ {FIELDS}
const typed = secret.filter((e) => e.value && !e.hasAttribute('data-clark-filled')), last = typed[typed.length - 1];
const names = all.filter((e) => ['text', 'email', 'tel'].includes(e.type) && !e.hasAttribute('data-clark-password') && !code(e)
  && e.value && (!last || e.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_FOLLOWING));
const named = names.filter((e) => /username|email/.test(e.autocomplete)), user = named[named.length - 1]
  || (last || names.some((e) => e.type === 'email') ? names[names.length - 1] : null);
if (last) window.clarkTyped = true;
return [user ? user.value : null, last ? last.value : null]; }}"""
# What the page wants now: a password or a code (or it is not there yet): "asked"; a password again, on a new page, so
# the last one was refused: "refused"; nothing more: "in".
ASKED = f"""() => {{ {FIELDS} return document.readyState === 'loading' ? 'asked'
  : secret.length > 0 ? (window.clarkTyped ? 'asked' : 'refused') : all.some(code) ? 'asked' : 'in'; }}"""

Channel = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def _app() -> Channel | None:
    from clark.device.overlay import (  # here: it loads the toast and audio code
        channel_file,
        connect,
        trusted,
    )

    return await connect(channel_file(), trusted)


@dataclass
class SignIn:
    """What the owner typed into one tab, until the site let them in; `clean` counts the looks with no field asking."""

    site: str
    at: float
    user: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    clean: int = 0


class Live:
    def __init__(self, engine: Engine, connect: Callable[[], Awaitable[Channel | None]] = _app):
        self.engine, self.connect = engine, connect
        self.ids: dict[Page, str] = {}
        self.titles: dict[Page, str] = {}
        self.sign_ins: dict[Page, SignIn] = {}
        self.made = 0
        self.writer: asyncio.StreamWriter | None = None
        self.wanted: object | None = None  # the last look the app asked for, until it asks for another
        self.watched: tuple[Page, CDPSession] | None = None
        self.leaving: dict[Page, asyncio.Future] = {}  # tabs let go that have not answered yet
        self.size = (WIDTH, 800)
        self.tasks: set[asyncio.Future] = set()
        engine.in_app = lambda: self.writer is not None

    async def run(self) -> None:
        while True:
            try:
                if channel := await self.connect():
                    await self._talk(*channel)
            except (OSError, ValueError, KeyError, TypeError, TimeoutError) as e:
                log.debug("live: the app is not reachable: %s", type(e).__name__)
            except Exception as e:  # noqa: BLE001 - the Agents' browser goes on without the page
                log.error("live: %s", type(e).__name__)
            await asyncio.sleep(RETRY_SECONDS)

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        inputs: asyncio.Queue[dict] = asyncio.Queue()
        jobs: list[asyncio.Task] = []
        try:
            await self._send(writer, {"type": "browser"})
            self.writer = writer
            jobs = [
                asyncio.create_task(c) for c in (self._tell(writer), self._listen(reader, inputs), self._work(inputs))
            ]
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        finally:
            self.writer = None
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            self._unwatch()
            writer.close()

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, message: dict) -> None:
        writer.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        await writer.drain()

    # --- the list

    async def _title(self, page: Page) -> str:
        with contextlib.suppress(PlaywrightError, TimeoutError):  # a page behind a dialog, or gone
            self.titles[page] = await asyncio.wait_for(page.title(), LOOK_SECONDS)
        return self.titles.get(page, "")

    async def _tabs(self) -> list[dict]:
        pages = [(agent, tabs, page) for agent, tabs in list(self.engine.tabs.items()) for page in list(tabs.pages)]
        for kept in (self.ids, self.titles, self.sign_ins):
            for gone in kept.keys() - {page for _, _, page in pages}:
                del kept[gone]
        for _, _, page in pages:
            if page not in self.ids:
                self.made += 1
                self.ids[page] = f"agent-{self.made}"
        titles = await asyncio.gather(*(self._title(page) for _, _, page in pages))
        return [
            {
                "id": self.ids[page],
                "agent": agent,
                "title": title,
                "url": "" if page.url.startswith("about:blank") else page.url,
                "step": tabs.step if tabs.waiting is page else None,
            }
            for (agent, tabs, page), title in zip(pages, titles, strict=True)
            if page in self.ids
        ]

    async def _tell(self, writer: asyncio.StreamWriter) -> None:
        last = None
        while True:
            if (now := await self._tabs()) != last:
                await self._send(writer, {"type": "tabs", "tabs": now})
                last = now
            await self._signed_in(writer)
            await asyncio.sleep(LOOK_SECONDS)

    # --- a sign-in by the owner's own hands

    async def _typed(self, page: Page) -> None:
        """Before the owner's Enter or click reaches the page: what its sign-in form holds. It may be the last look."""
        for frame in page.frames:
            at = urlsplit(frame.url)
            if at.scheme != "https" and not self.engine.insecure:
                continue
            with contextlib.suppress(PlaywrightError, TimeoutError):
                user, password = await asyncio.wait_for(frame.evaluate(TYPED), TYPED_SECONDS)
                if user is None and password is None:
                    continue
                held = self.sign_ins.get(page)
                if held is None or held.site != at.hostname:
                    held = SignIn(at.hostname or "", 0)
                # a form in two pages: the user's name first, then the password alone
                self.sign_ins[page] = SignIn(held.site, time.monotonic(), user or held.user, password or held.password)

    async def _signed_in(self, writer: asyncio.StreamWriter) -> None:
        """Tells the app of each sign-in whose page asks for nothing any more. A refused one asks again."""
        steps = {tabs.waiting for tabs in self.engine.tabs.values()}
        for page, held in list(self.sign_ins.items()):
            if time.monotonic() - held.at > SIGN_IN_SECONDS:
                del self.sign_ins[page]
            elif held.password is not None:
                try:
                    said = (
                        {"asked"}
                        if page in steps
                        else {await asyncio.wait_for(frame.evaluate(ASKED), LOOK_SECONDS) for frame in page.frames}
                    )
                except (PlaywrightError, TimeoutError):  # on its way to another page
                    said = {"asked"}
                if "refused" in said:
                    held.password = None
                held.clean = held.clean + 1 if said == {"in"} else 0
                if held.clean >= 2 and self.sign_ins.get(page) is held:
                    del self.sign_ins[page]
                    if tab := self.ids.get(page):
                        await self._send(
                            writer,
                            {
                                "type": "signin",
                                "tab": tab,
                                "site": held.site,
                                "user": held.user,
                                "password": held.password,
                            },
                        )

    # --- the pictures

    def _spawn(self, job: Awaitable) -> asyncio.Future:
        task = asyncio.ensure_future(job)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def _unwatch(self) -> None:
        """The watched tab is let go, at once for this side; the page gives up the app's size when it can. Nothing waits
        for that but the next look at the same tab: behind a dialog the page answers nothing."""

        async def leave(session: CDPSession) -> None:
            with contextlib.suppress(PlaywrightError):
                await session.send("Page.stopScreencast")
                await session.send("Emulation.clearDeviceMetricsOverride")
                await session.detach()

        self.wanted = None
        if self.watched is not None:
            page, session = self.watched
            self.watched = None
            left = self.leaving[page] = self._spawn(leave(session))
            left.add_done_callback(lambda _: self.leaving.pop(page, None))

    def _watch(self, tab: str | None, ratio: float) -> None:
        """Pictures of `tab`, as soon as its page answers. No input waits for it."""
        self._unwatch()
        page, writer = self._page(tab), self.writer
        if page is not None and writer is not None:
            self.wanted = object()
            self._spawn(self._show(page, tab, ratio, writer, self.wanted))

    async def _show(
        self, page: Page, tab: str | None, ratio: float, writer: asyncio.StreamWriter, wanted: object
    ) -> None:
        with contextlib.suppress(PlaywrightError):  # the tab closed, or it is watched no more
            if left := self.leaving.get(page):  # or its last commands would undo these
                await asyncio.wait({left})
            if self.wanted is not wanted:
                return
            session = await page.context.new_cdp_session(page)
            if self.wanted is not wanted:
                await session.detach()
                return
            self.watched = page, session
            await self._cast(session, tab, ratio, writer)

    async def _cast(self, session: CDPSession, tab: str | None, ratio: float, writer: asyncio.StreamWriter) -> None:
        height = round(WIDTH * min(max(ratio, 0.4), 2.0))

        async def show(frame: dict) -> None:
            with contextlib.suppress(PlaywrightError, OSError):  # the tab closed, or the app
                if self.watched is None or self.watched[1] is not session:
                    return
                self.size = (frame["metadata"]["deviceWidth"], frame["metadata"]["deviceHeight"])
                await self._send(writer, {"type": "frame", "tab": tab, "jpeg": frame["data"]})
                await session.send("Page.screencastFrameAck", {"sessionId": frame["sessionId"]})

        def came(frame: dict) -> None:
            self._spawn(show(frame))

        session.on("Page.screencastFrame", came)
        await session.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": WIDTH, "height": height, "deviceScaleFactor": 0, "mobile": False},
        )
        await session.send(
            "Page.startScreencast", {"format": "jpeg", "quality": 80, "maxWidth": 2 * WIDTH, "maxHeight": 4 * WIDTH}
        )

    # --- the owner's hands

    def _page(self, tab: str | None) -> Page | None:
        return next((page for page, i in self.ids.items() if i == tab), None)

    async def _listen(self, reader: asyncio.StreamReader, inputs: asyncio.Queue[dict]) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if message.get("kind") != "move" or inputs.qsize() < QUEUED:
                inputs.put_nowait(message)

    async def _work(self, inputs: asyncio.Queue[dict]) -> None:
        while True:
            message = await inputs.get()
            if message.get("kind") == "move" and not inputs.empty():
                continue  # Chrome takes one move a frame: a click behind forty would come most of a second late
            try:
                async with asyncio.timeout(INPUT_SECONDS):
                    await self._do(message)
            except (PlaywrightError, TimeoutError, Refused, KeyError, TypeError, ValueError) as e:
                log.debug("live: %s: %s", message.get("type"), type(e).__name__)  # never what was typed

    async def _do(self, m: dict) -> None:
        kind = m["type"]
        if kind == "watch":
            self._watch(m.get("tab"), float(m.get("ratio", 0)))
            return
        page = self._page(m.get("tab"))
        if page is None:
            return
        if kind == "act":
            await self._act(page, m["act"], m.get("url"))
        elif kind == "mouse":
            await page.mouse.move(m["x"] * self.size[0], m["y"] * self.size[1])
            if m["kind"] == "down":
                await self._typed(page)
                await page.mouse.down(button=m["button"], click_count=m["clicks"])
            elif m["kind"] == "up":
                await page.mouse.up(button=m["button"], click_count=m["clicks"])
            elif m["kind"] == "wheel":
                await page.mouse.wheel(m["dx"], m["dy"])
        elif kind == "key":
            if m["key"] == "Enter":
                await self._typed(page)
            await page.keyboard.press(m["key"])
        elif kind == "text":
            await page.keyboard.insert_text(m["text"])
        elif kind == "compose" and self.watched is not None:
            end = len(m["text"].encode("utf-16-le")) // 2
            await self.watched[1].send(
                "Input.imeSetComposition", {"text": m["text"], "selectionStart": end, "selectionEnd": end}
            )

    async def _act(self, page: Page, act: str, url: str | None) -> None:
        if act == "close":
            await page.close()
        elif act == "reload":
            await page.reload(wait_until="commit")
        elif act == "back":
            await page.go_back(wait_until="commit")
        elif act == "forward":
            await page.go_forward(wait_until="commit")
        elif act == "go":
            await self.engine.allowed(url or "")
            await page.goto(url or "", wait_until="commit")
