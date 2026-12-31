"""One Agent's tabs: which are open and which it sees, what they load, the dialog one of them waits on and the files
they gave."""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable

from playwright.async_api import Dialog, Download, Page, Request, Response
from playwright.async_api import Error as PlaywrightError

from clark.browser.answers import Refused
from clark.browser.downloads import PdfFile
from clark.browser.hand import Hand
from clark.browser.reading import Reading

SETTLE_SECONDS = 3
REACT_SECONDS = 0.2  # a page starts what an action asked for (a request, a new tab, a dialog) within twice this,
# and what a finished request leads to (another one, the text it brought) within this
# requests waited for
TEXT, PICTURE = (
    ("document", "script", "stylesheet", "xhr", "fetch"),
    ("image", "stylesheet", "font"),
)


def dialog_text(d: Dialog) -> str:
    return f"{d.type}: {d.message}" + (f"\nDefault: {d.default_value}" if d.default_value else "")


class Tabs:
    def __init__(self):
        self.pages: list[Page] = []
        self.current: Page | None = None
        self.downloads: list[Download | PdfFile] = []
        self.dialogs: list[Dialog] = []  # those that wait for an answer, at most one a tab
        self.acting: asyncio.Future | None = None  # an action a dialog holds up
        self.loading: dict[Page, set[Request]] = {}  # each tab's requests on their way
        self.waiting: Page | None = None  # the tab with a step only the owner can do, and what it is
        self.step = ""
        self.lock = asyncio.Lock()  # one operation at a time
        self.hand = Hand()
        self.reading = Reading()
        self._asked = asyncio.Event()  # a dialog opened
        self._jobs: set[asyncio.Future] = set()  # what goes on beside the operations

    def ended(self) -> None:
        """Chrome is gone, and all of these with it."""
        self.pages, self.current, self.downloads, self.dialogs = [], None, [], []
        self.reading, self.loading = Reading(), {}

    def adopt(self, page: Page, public: Callable[[str], bool], popped: Callable[[Page], object]) -> None:
        """`page` is this Agent's now, and the one it sees; `popped`: a page this one opened, adopted too."""
        loading = self.loading[page] = set()

        def closed(_: Page) -> None:
            self.loading.pop(page, None)
            self.dialogs = [d for d in self.dialogs if d.page is not page]
            if page in self.pages:
                self.pages.remove(page)
            if self.current is page:
                self.current = self.pages[-1] if self.pages else None

        def crashed(_: Page) -> None:  # its page answers nothing any more, not even a new address
            closed(page)
            self._spawn(page.close())

        def popup(new: Page) -> None:  # the page opened a tab or window: it is this Agent's, and the one it sees
            self.adopt(new, public, popped)
            popped(new)

        def pdf(r: Response) -> None:  # the tab shows a PDF in the viewer
            if (
                r.frame == page.main_frame
                and r.request.is_navigation_request()
                and r.headers.get("content-type", "").split(";")[0].strip().lower() == "application/pdf"
            ):
                self.downloads.append(PdfFile(page.context, r.url, public))

        def dialog(d: Dialog) -> None:
            self.dialogs.append(d)
            self._asked.set()

        page.on("close", closed)
        page.on("crash", crashed)
        page.on("popup", popup)
        page.on("dialog", dialog)
        page.on("download", self.downloads.append)
        page.on("response", pdf)
        page.on("request", loading.add)
        page.on("requestfinished", loading.discard)
        page.on("requestfailed", loading.discard)
        self.pages.append(page)
        self.current = page

    @property
    def dialog(self) -> Dialog | None:
        """The one to answer now."""
        return self.dialogs[0] if self.dialogs else None

    def page(self) -> Page:
        """The current tab, for an operation on it."""
        if self.current is None:
            raise Refused("You have no open tab; use browser_open.", "no_tab")
        if self.dialog is not None:
            raise Refused(
                "The page waits on a dialog; answer it with browser_dialog.",
                "dialog_open",
                dialog_text(self.dialog),
            )
        return self.current

    def _spawn(self, job: Awaitable) -> asyncio.Future:
        job = asyncio.ensure_future(job)
        self._jobs.add(job)
        job.add_done_callback(lambda f: (self._jobs.discard(f), f.cancelled() or f.exception()))
        return job

    async def act(self, action: Awaitable) -> Dialog | None:
        """Runs `action` to its end, or until the page asks something: a page behind a dialog answers nothing."""
        self._asked.clear()
        acting, asked = asyncio.ensure_future(action), asyncio.ensure_future(self._asked.wait())
        try:
            await asyncio.wait({acting, asked}, return_when=asyncio.FIRST_COMPLETED)
            if self.dialog is None or (acting.done() and acting.exception()):
                await acting
                return self.dialog
            if not acting.done():
                self.acting = self._spawn(acting)  # it goes on once the dialog is answered
            return self.dialog
        except asyncio.CancelledError:
            acting.cancel()
            raise
        finally:
            asked.cancel()

    async def look[T](self, reading: Awaitable[T]) -> T:
        """What `reading` finds on the page. Given up when a dialog opens: the page would answer nothing before the
        dialog is answered, which takes another operation of this Agent."""
        self._asked.clear()
        looking, asked = asyncio.ensure_future(reading), asyncio.ensure_future(self._asked.wait())
        try:
            if self.dialog is None:
                await asyncio.wait({looking, asked}, return_when=asyncio.FIRST_COMPLETED)
            if not looking.done():
                self.page()  # refuses, with the dialog
            return await looking
        finally:
            looking.cancel()
            asked.cancel()

    async def loaded(
        self, page: Page, kinds: tuple[str, ...], end: float, before: frozenset[Request] = frozenset()
    ) -> bool:
        """Waits, until `end` at most, for the tab's requests of these kinds but not those in `before`; False: there
        were none."""

        def coming() -> bool:
            return any(r.resource_type in kinds for r in self.loading.get(page, set()) - before)

        if not coming():
            return False
        while coming() and time.monotonic() < end:
            await asyncio.sleep(0.05)
        return True

    async def settle(self, page: Page, before: frozenset[Request] = frozenset()) -> None:
        """Until the page has what an action asked for. Not Playwright's "networkidle": that waits on a page that polls
        for as long as it may, and not at all for a request made after the page once rested."""
        end = time.monotonic() + SETTLE_SECONDS
        while (left := end - time.monotonic()) > 0:  # a page that never rests is read as it is
            with contextlib.suppress(PlaywrightError):
                await page.wait_for_load_state("domcontentloaded", timeout=left * 1000)
            await asyncio.sleep(REACT_SECONDS)
            if not await self.loaded(page, TEXT, end, before):
                return
