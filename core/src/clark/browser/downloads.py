"""Files a page gives an Agent: what the site calls them, made safe, and a PDF that Chrome's viewer shows."""

import asyncio
import contextlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

import httpx
from playwright.async_api import BrowserContext, Download
from playwright.async_api import Error as PlaywrightError

from clark.browser.answers import Refused
from clark.connectors.web_guard import UrlRefused, guarded_client

ANSWER_SECONDS = 30  # a server that says nothing for so long
PDF_SECONDS, PDF_BYTES = 120, 200 << 20  # a saved PDF: its whole fetch, its size
HOST = re.compile(r"[a-z0-9.-]+|[0-9a-f:.]+")  # a DNS name or IP literal, as httpx gives it
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)


class PdfFile:
    """A PDF a tab shows in Chrome's viewer, offered as a download: the viewer shows an Agent nothing. It is fetched
    again, with the tab's cookies, when it is saved, by a client that connects only to the public address it checked
    (`guarded_client`), at every redirect."""

    def __init__(self, context: BrowserContext, url: str, public: Callable[[str], bool]):
        self.context, self.url, self.public = context, url, public
        name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "document"
        self.suggested_filename = name if name.lower().endswith(".pdf") else f"{name}.pdf"

    async def failure(self) -> str | None:
        return None

    async def save_as(self, path: Path) -> None:
        # ponytail: a GET of the address; a PDF that a form's POST returned would need the viewer's own bytes
        created = False
        try:
            async with (
                asyncio.timeout(PDF_SECONDS),
                guarded_client(timeout=httpx.Timeout(ANSWER_SECONDS), public=self.public) as client,
            ):
                url = httpx.URL(self.url)
                for _ in range(5):  # redirects by hand: each hop gets the cookies the tab has for it
                    host = url.host.lower()
                    if url.scheme not in ("http", "https") or url.userinfo or not HOST.fullmatch(host):
                        raise Refused("The PDF moved to an address Clark does not open.", "url_refused")
                    # `Cookie` leaves these optional for add_cookies' sake; one Playwright reads back carries them all.
                    jar = cast(list[dict], await self.context.cookies(str(url)))
                    cookies = "; ".join(
                        f"{c['name']}={c['value']}"
                        for c in jar
                        if host == c["domain"].lstrip(".") or host.endswith("." + c["domain"].lstrip("."))
                    )
                    headers = {"Accept-Encoding": "identity"} | ({"Cookie": cookies} if cookies else {})
                    async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
                        if response.is_redirect:
                            url = url.join(response.headers["location"])
                            continue
                        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                        if not response.is_success or kind != "application/pdf":
                            raise PlaywrightError(f"the PDF answered {response.status_code} {kind}")
                        if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                            raise PlaywrightError("the PDF came compressed")  # its size would not be what is counted
                        size = 0
                        with path.open("wb") as out:  # `save` took the name
                            created = True
                            async for chunk in response.aiter_raw():
                                size += len(chunk)
                                if size > PDF_BYTES:
                                    raise PlaywrightError(f"the PDF is larger than {PDF_BYTES >> 20} MB")
                                out.write(chunk)
                        return
                raise PlaywrightError("the PDF redirected too often")
        except BaseException as e:  # nothing half-written stays
            if created:
                path.unlink(missing_ok=True)
            if isinstance(e, UrlRefused):
                raise Refused(
                    "The PDF is on an address that is not a public web address.", "url_refused", str(e)
                ) from e
            if isinstance(e, TimeoutError):
                raise PlaywrightError(f"the PDF took longer than {PDF_SECONDS} seconds") from e
            raise


def file_name(suggested: str) -> str:
    """A site's file name made safe for Windows: no folder, no reserved name or character."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", suggested).strip(" .")[-150:].strip(" .")
    return f"_{name}" if not name or RESERVED.fullmatch(name) else name


def free_path(folder: Path, name: str) -> Path:
    """`name` in `folder`, numbered when it is taken: nothing there is ever replaced."""
    path, n = folder / name, 1
    while path.exists():
        n += 1
        path = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
    return path


async def save(download: Download | PdfFile, folder: Path) -> Path:
    """`download`, once it has ended, as a new file in `folder`."""
    if why := await download.failure():  # waits for its end
        raise Refused("The download failed.", "download_failed", why)
    folder.mkdir(parents=True, exist_ok=True)
    path = free_path(folder, file_name(download.suggested_filename))
    path.touch(exist_ok=False)  # the name is taken at once: another Agent may save the same one meanwhile
    try:
        await download.save_as(path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):  # Windows' mark of a file from the internet; exFAT has none
        Path(f"{path}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\n", encoding="ascii")
    return path
