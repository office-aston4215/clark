"""The browser itself (D-GD): the installed Chrome (else Edge), driven by Playwright over a pipe, with a profile that
stays, so a sign-in lasts. None of Playwright's own switches: a site sees the owner's ordinary Chrome (its own user
agent, its PDF viewer and plugins, a real window, no `navigator.webdriver`). Clicks and keys come with short random
pauses, as a person's do. A PDF shows in Chrome's viewer, and the Agent gets it as a download.

The window lives off the screen, not minimized (a minimized one tells a page its window is 157 by 25) and out of the
taskbar: tabs open in the background, so the owner's screen and focus stay theirs. The Clark app shows the tabs live on
its Browser page (`live`). `owner` is for the steps that are the owner's (a two-step code, a CAPTCHA): on that page, or
in the window itself when the app is not connected.

Every Agent has its own tabs, downloads and open dialog; one operation at a time runs for each. The sign-in state is
shared: it is the owner's. A stored credential's value is read here, right before it is typed, and `redact` keeps it
out of every answer; no exception text of that path is logged or returned."""

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from clark.browser.answers import Answer, Refused
from clark.browser.chrome import ACT_SECONDS, Chrome
from clark.browser.downloads import save
from clark.browser.hand import pause
from clark.browser.reading import snapshot_of, text_of
from clark.browser.redact import SENSITIVE, Redactor
from clark.browser.tabs import PICTURE, REACT_SECONDS, SETTLE_SECONDS, Tabs, dialog_text
from clark.common import credentials as creds
from clark.connectors.web_guard import UrlRefused, checked, public_address

log = logging.getLogger(__name__)

TYPED_CHARS = 200  # a longer text is put in at once: key by key it would take minutes
OPEN_SECONDS = 30
OWNER_STEP = "Finish this step on the page."
TOTP_MARGIN_SECONDS = 5
# A code field of one character is one of a row: all of them are marked, as each will hold a digit of the code
BOXES = """e => e.maxLength === 1 && (document.querySelectorAll('input[maxlength="1"]')
  .forEach(i => i.setAttribute('data-clark-filled', '')), true)"""
REF = re.compile(r"(f\d+)?e\d+")
READABLE = ("http", "https", "about", "blob", "data")  # never file:, chrome: (its settings hold passwords) or devtools:


class Engine:
    def __init__(
        self,
        profile: Path,
        *,
        headless: bool = False,
        public: Callable[[str], bool] = public_address,
        insecure: bool = False,
        entry: Callable[[str], creds.Entry | None] = creds.load,
    ):
        """`headless`, `public`, `insecure` (credentials over http) and `entry` are for the tests."""
        self.public, self.insecure, self.entry = public, insecure, entry
        self.redactor = Redactor()
        self.in_app: Callable[[], bool] = lambda: False  # the Clark app shows the tabs (`live`)
        self.tabs: dict[str, Tabs] = {}
        self._shown = False  # the browser's window is before the owner, for one step or several
        self.chrome = Chrome(profile, headless=headless, public=public, ended=self._ended)

    def _ended(self) -> None:
        for tabs in self.tabs.values():
            tabs.ended()

    async def close(self) -> None:
        await self.chrome.close()

    async def _put_away(self, page: Page) -> None:
        """Out of the owner's way, unless they are at a step of theirs: every tab is in the same window."""
        if not any(t.waiting is not None for t in self.tabs.values()):
            self._shown = False
            await self.chrome.window(page, away=True)

    async def _new_tab(self, tabs: Tabs) -> Page:
        async def opened() -> Page:
            page = await self.chrome.new_tab()
            tabs.adopt(page, self.public, lambda new: self.chrome.job(self._put_away(new)))
            return page

        # shielded: a cancelled call would leave a tab that is no Agent's, which nobody could close
        return await asyncio.shield(self.chrome.job(opened()))

    async def _check(self, url: str) -> None:
        """Web addresses only, and never the owner's own machines and networks (as `web_fetch`, D-DW)."""
        parts = urlsplit(url)
        if parts.scheme not in READABLE:
            raise Refused(
                "The tab shows a page of the computer or the browser itself; Clark does not read it. Use browser_open.",
                "url_refused",
            )
        if parts.scheme in ("http", "https"):
            host = parts.hostname or ""
            try:
                await checked(host, 443, public=self.public)
            except UrlRefused:
                raise Refused("That host is not a public web address; Clark does not open it.", "url_refused") from None

    async def allowed(self, url: str) -> None:
        """An address to open: http or https, no user name or password in it, a public host."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise Refused(
                "Only http and https addresses, without a user name or password in them.", "invalid_arguments"
            )
        await self._check(url)

    def _locator(self, page: Page, ref: Any) -> Locator:
        if not isinstance(ref, str) or not REF.fullmatch(ref):
            raise Refused("ref is an element's ref from browser_read, such as e12.", "invalid_arguments")
        return page.locator(f"aria-ref={ref}")

    async def _done(self, tabs: Tabs, text: str, action: Awaitable, page: Page, whole: bool = False) -> Answer:
        """The action, then what it changed on the page, or the `whole` page."""
        before, loading = len(tabs.downloads), frozenset(tabs.loading.get(page, ()))
        if dialog := await tabs.act(action):
            return Answer(text + " The page opened a dialog; answer it with browser_dialog.", dialog_text(dialog))
        await asyncio.sleep(REACT_SECONDS)
        await tabs.settle(page, loading)
        if tabs.current not in (page, None):
            text += " A new tab opened and is now the current one."
            await tabs.settle(tabs.current)
        if len(tabs.downloads) > before:
            text += f" A download started (number {len(tabs.downloads)}); save it with browser_download."
        return await self._read(tabs, text, whole=whole)

    async def _read(
        self, tabs: Tabs, text: str = "", offset: int = 0, plain: bool = False, whole: bool = True
    ) -> Answer:
        """The current tab as it is now, after what `text` tells."""
        if tabs.current is None:
            return Answer(f"{text} The tab closed; no tab is open.".strip())
        try:
            return await tabs.look(self._look(tabs, tabs.current, text, offset, plain, whole))
        except Refused as e:
            if e.code != "dialog_open":
                raise
            return Answer(f"{text} The page opened a dialog; answer it with browser_dialog.".strip(), e.detail)

    async def _look(self, tabs: Tabs, page: Page, text: str, offset: int, plain: bool, whole: bool) -> Answer:
        await self._check(page.url)
        if offset == 0 or not tabs.reading.has(page):
            body = await (text_of(page) if plain else snapshot_of(page))
            tabs.reading.keep(page, self.redactor.clean(body))  # whole: a cut value would not be found
            await self._check(page.url)  # it may have moved on while it was read
        part, note = await tabs.reading.part(offset, whole)
        number, title = tabs.pages.index(page) + 1, await page.title()
        if not plain and offset == 0:
            tabs.reading.given()  # last: a read that failed before was not given to the Agent
        return Answer(
            f"{text}\nTab {number} of {len(tabs.pages)}; {note}.".strip(), f"URL: {page.url}\nTitle: {title}\n\n{part}"
        )

    # --- the operations: `op_<name>(tabs, args)`

    async def run(self, agent: str, op: str, args: dict) -> Answer:
        """One operation for `agent`. Raises Refused; its text and an Answer's are already clean."""
        tabs = self.tabs.setdefault(agent, Tabs())
        try:
            async with tabs.lock:
                answer = await getattr(self, f"op_{op}")(tabs, args)
        except Refused as e:
            detail = self.redactor.clean(e.detail) if e.detail else None
            raise Refused(self.redactor.clean(e.text), e.code, detail, e.effect) from None
        except PlaywrightTimeout as e:
            raise Refused(
                "The page did not do that in time: the element may be hidden, covered or gone. Read the page again.",
                "timeout",
                self.redactor.clean(e.message),
                "unknown",
            ) from None
        except PlaywrightError as e:
            if "has been closed" in e.message:
                await self.chrome.check()
            raise Refused(
                "The browser could not do that. Read the page again.",
                "browser_error",
                self.redactor.clean(e.message),
                "unknown",
            ) from None
        answer.text = self.redactor.clean(answer.text)
        answer.page = self.redactor.clean(answer.page) if answer.page else answer.page
        return answer

    async def op_open(self, tabs: Tabs, a: dict) -> Answer:
        url = a["url"]
        await self.allowed(url)
        await self.chrome.running()
        page = await self._new_tab(tabs) if a.get("new_tab") or tabs.current is None else tabs.page()

        async def go() -> None:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=OPEN_SECONDS * 1000)
            except PlaywrightError as e:
                if "Download is starting" not in e.message and "ERR_ABORTED" not in e.message:  # a file, not a page
                    raise

        return await self._done(tabs, "Opened.", go(), page, whole=True)

    async def op_read(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        if wait := a.get("wait_for"):
            try:
                await page.get_by_text(wait).first.wait_for(state="visible", timeout=OPEN_SECONDS * 1000)
            except PlaywrightTimeout:
                return await self._read(
                    tabs, f"The text to wait for did not appear in {OPEN_SECONDS} s.", 0, bool(a.get("plain"))
                )
        return await self._read(tabs, "", a.get("offset", 0), bool(a.get("plain")))

    async def op_click(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        await self._check(page.url)
        target = self._locator(page, a["ref"])

        async def click() -> None:
            at = await tabs.hand.glide(page, target)  # what lies under its way may open a dialog too
            await target.click(click_count=2 if a.get("double") else 1, delay=random.uniform(40, 120), position=at)

        return await self._done(tabs, "Clicked.", click(), page)

    async def op_type(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        await self._check(page.url)
        target, text = self._locator(page, a["ref"]), a["text"]
        tag = await target.evaluate("e => e.tagName")

        async def put() -> None:
            if tag == "SELECT":
                await target.select_option(label=text)
            elif a.get("keys") or len(text) <= TYPED_CHARS:  # key by key, as a person types
                await target.fill("")
                field = await target.element_handle()  # a locator would wait for one that went, without end
                await pause()
                for char in text:
                    await field.type(char, timeout=0)
                    await pause(0.04, 0.16)
            else:
                await target.fill(text)
            if a.get("submit"):
                await pause()
                await target.press("Enter")

        return await self._done(tabs, "Typed.", put(), page)

    async def op_key(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        await self._check(page.url)
        await pause()
        return await self._done(tabs, "Pressed.", page.keyboard.press(a["key"], delay=random.uniform(30, 90)), page)

    async def op_scroll(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        if a.get("ref"):
            action = self._locator(page, a["ref"]).scroll_into_view_if_needed()
        else:
            sign = -1 if a.get("direction") == "up" else 1
            action = page.evaluate("d => window.scrollBy(0, d * innerHeight * 0.85)", sign)
        return await self._done(tabs, "Scrolled.", action, page)

    async def op_upload(self, tabs: Tabs, a: dict) -> Answer:
        page = tabs.page()
        await self._check(page.url)
        target = self._locator(page, a["ref"])

        async def put() -> None:
            if await target.evaluate("e => e.tagName === 'INPUT' && e.type === 'file'"):
                await target.set_input_files(a["paths"])
                return
            async with page.expect_file_chooser() as chooser:  # a button that opens the file dialog
                await target.click()
            await (await chooser.value).set_files(a["paths"])

        return await self._done(tabs, f"Chose {len(a['paths'])} file(s) for the page.", put(), page)

    async def op_download(self, tabs: Tabs, a: dict) -> Answer:
        number = a.get("number") or len(tabs.downloads)
        if not 1 <= number <= len(tabs.downloads):
            raise Refused("There is no such download; click what starts it first.", "not_found")
        path = await save(tabs.downloads[number - 1], Path(a["folder"]))
        return Answer("Saved.", f"File: {path}\nBytes: {path.stat().st_size}")

    async def op_screenshot(self, tabs: Tabs, a: dict) -> Answer:
        return await tabs.look(self._picture(tabs, tabs.page(), bool(a.get("full"))))

    async def _picture(self, tabs: Tabs, page: Page, full: bool) -> Answer:
        await self._check(page.url)
        # before the look for secrets, never after it
        await tabs.loaded(page, PICTURE, time.monotonic() + SETTLE_SECONDS)
        await self._check(page.url)
        for frame in page.frames:  # a field is covered below; a page that writes the value out cannot be
            if self.redactor.holds(await frame.evaluate("document.body ? document.body.innerText : ''")):
                raise Refused(
                    "The page shows a password or code as plain text: no picture of it is taken.", "secret_shown"
                )
        image = await page.screenshot(
            full_page=full, mask=[f.locator(SENSITIVE) for f in page.frames], timeout=OPEN_SECONDS * 1000
        )
        return Answer("Screenshot taken.", f"URL: {page.url}\nTitle: {await page.title()}", image)

    async def op_tabs(self, tabs: Tabs, a: dict) -> Answer:
        def nth(n: int) -> Page:
            if not 1 <= n <= len(tabs.pages):
                raise Refused("There is no tab with that number.", "not_found")
            return tabs.pages[n - 1]

        chosen, closing = (nth(a[k]) if a.get(k) else None for k in ("select", "close"))
        if chosen is not None:
            tabs.current = chosen
        if closing is not None:
            await closing.close()
        rows = [f"{i}{' (current)' if p is tabs.current else ''}: {p.url}" for i, p in enumerate(tabs.pages, 1)]
        rows += [f"download {i}: {d.suggested_filename}" for i, d in enumerate(tabs.downloads, 1)]
        return Answer(f"{len(tabs.pages)} tab(s) open.", "\n".join(rows) or None)

    async def op_dialog(self, tabs: Tabs, a: dict) -> Answer:
        dialog, page = tabs.dialog, tabs.current
        if dialog is None or page is None:
            raise Refused("No dialog is open.", "not_found")
        tabs.dialogs.remove(dialog)
        acting, tabs.acting = tabs.acting, None

        async def answer() -> None:
            if a["accept"]:
                await dialog.accept(a.get("text") or None) if dialog.type == "prompt" else await dialog.accept()
            else:
                await dialog.dismiss()
            if acting is not None:  # what the dialog held up; its own failure is not the answer's
                await asyncio.wait({acting}, timeout=ACT_SECONDS)

        return await self._done(tabs, "Accepted." if a["accept"] else "Dismissed.", answer(), page)

    async def op_credential(self, tabs: Tabs, a: dict) -> Answer:
        """Types one part of a stored credential into a field of a site it is for. Nothing here may carry the value
        out."""
        page, name, part = tabs.page(), a["name"], a["part"]
        await self._check(page.url)
        element = await self._locator(page, a["ref"]).element_handle()
        frame = await element.owner_frame()  # the field's own page decides, not the one around it
        at = urlsplit(frame.url if frame else "")
        if creds.site_allowed(at.hostname, "chrome.exe", [], a["sites"]) != "ok":
            raise Refused(
                f"Credential '{name}' is not for this site; nothing was typed. The owner sets its sites on the Devices page.",
                "wrong_site",
            )
        if at.scheme != "https" and not self.insecure:
            raise Refused("The page is not https; nothing was typed.", "wrong_site")
        kind = await element.evaluate("e => e.tagName === 'INPUT' ? e.type : ''")
        if (
            (kind != "password")
            if part == "password"
            else (kind not in ("text", "email", "tel", "number", "password") or (part == "user" and kind == "password"))
        ):
            raise Refused(f"That is not a field for a {part}; nothing was typed.", "wrong_field")
        try:
            value = a.get("value") if part == "code" else getattr(self.entry(name), part, None)
            if value is None:
                raise Refused(f"There is no stored {part} for credential '{name}'.", "not_found")
            if part == "totp":
                value, wait = creds.code_for_typing(value, time.time(), TOTP_MARGIN_SECONDS)
                await asyncio.sleep(wait)
            self.redactor.add(value, part)  # before it is anywhere on the page
            boxes = part in ("totp", "code") and await element.evaluate(BOXES)
            await element.evaluate("e => e.setAttribute('data-clark-filled', '')")
            if boxes:  # the page itself moves on to the next box
                await element.type(value)
            else:
                await element.fill(value)  # this very element: gone if the page moved on since the check
        except creds.CredentialError as e:  # names the credential and part, never a value
            raise Refused(str(e), "not_found") from None
        except PlaywrightError:  # its text repeats the value
            raise Refused(
                "The field did not take the value. Read the page again.", "browser_error", effect="unknown"
            ) from None
        return Answer(f"Typed the {part} of credential '{name}'. The value is not shown to you.")

    async def op_owner(self, tabs: Tabs, a: dict) -> Answer:
        """The owner's own step: the tab before them (in the app, else in the browser's own window) until it moves on,
        they close it, or time is up."""
        page = tabs.page()

        def place() -> str:
            return urlunsplit(urlsplit(page.url)[:3] + ("", ""))

        start, until, end = place(), a.get("until"), time.monotonic() + a["minutes"] * 60
        tabs.waiting, tabs.step, window = page, a.get("step") or OWNER_STEP, False
        try:
            checking = None
            while page in tabs.pages and time.monotonic() < end:
                if checking is None or checking.done():  # nothing else here would notice that the browser ended
                    checking = self.chrome.job(self.chrome.check())
                if not window and not self.in_app():  # the app is not there, or it ended meanwhile
                    window = self._shown = True
                    await self.chrome.window(page, away=False)
                    await page.bring_to_front()
                if (until in page.url) if until else (place() != start):
                    await tabs.settle(page)
                    return await self._read(
                        tabs, "The page moved on. Check that the owner's step is finished; if not, wait again."
                    )
                await asyncio.sleep(0.5)
        finally:
            tabs.waiting = None
            context = self.chrome.context
            if self._shown and context is not None and (left := [page] if page in tabs.pages else context.pages):
                await self._put_away(left[0])
        if page.is_closed():
            raise Refused("The owner closed the tab.", "closed")
        if page not in tabs.pages:
            raise Refused("The tab ended with its browser or crashed; open it again with browser_open.", "closed")
        raise Refused(f"The owner has not finished in {a['minutes']} minutes; tell them, then wait again.", "timeout")
