"""What an Agent reads of a page: its accessibility snapshot or its text, in parts, and after an action only the lines
that changed."""

import asyncio
import contextlib
import difflib
import re

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from clark.browser.redact import SENSITIVE, hide_fields

PAGE_CHARS = 30_000  # one page of a snapshot or text; `offset` gives the rest
SMALL_CHARS = 4000  # a page up to this is given whole after every action
# Playwright marks what shows a hand; a link or button is known to be clickable
HAND = re.compile(r"^(\s*- (?:link|button)\b.*\]) \[cursor=pointer\](?=:|$)", re.MULTILINE)


def changes(before: str, after: str) -> str | None:
    """The lines of snapshot `after` that are new ("+") below the ones they stand under, and those gone ("-"); None when
    the whole page says it as briefly. The idea is Playwright MCP's incremental snapshots: a ref stays with its
    element."""
    old, new = before.split("\n"), after.split("\n")
    limit = min(len(after), PAGE_CHARS) / 2
    if sum(map(len, set(old) ^ set(new))) >= limit:  # another page: no need to compare line by line
        return None
    out: list[str] = []
    told: set[int] = set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            continue
        out += [f"- {line}" for line in old[i1:i2]]
        above, depth = [], len(new[j1]) - len(new[j1].lstrip()) if j1 < j2 else 0
        for j in range(j1 - 1, -1, -1):
            if depth == 0 or j in told:
                break
            if (d := len(new[j]) - len(new[j].lstrip())) < depth:
                above.append(j)
                depth = d
        out += [f"  {new[j]}" for j in reversed(above)] + [f"+ {line}" for line in new[j1:j2]]
        told |= {*above, *range(j1, j2)}
    text = "\n".join(out)
    return text if len(text) < limit else None


async def _held(page: Page) -> list[str]:
    """What the sensitive fields hold now, in every frame. A frame that cannot be asked fails the read: its snapshot
    could show a password."""
    held: list[str] = []
    for frame in page.frames:
        try:
            held += await frame.eval_on_selector_all(
                SENSITIVE, "all => all.map(e => e.value).filter(v => typeof v === 'string' && v)"
            )
        except PlaywrightError:
            if not frame.is_detached():
                raise
    return held


async def snapshot_of(page: Page) -> str:
    """Its accessibility snapshot, without what its sensitive fields hold."""
    held = await _held(page)  # before and after: a page may fill or clear a field meanwhile
    body = await page.aria_snapshot(mode="ai")
    return HAND.sub(r"\1", hide_fields(body, [*held, *await _held(page)]))


async def text_of(page: Page) -> str:
    """The visible text of its frames."""
    parts = []
    for frame in page.frames:
        with contextlib.suppress(PlaywrightError):
            parts.append(await frame.evaluate("document.body ? document.body.innerText : ''"))
    return "\n\n".join(p for p in parts if p.strip())


class Reading:
    """What one Agent read last: `offset` pages through it, and what an action changed is told against the last
    snapshot the Agent was given."""

    def __init__(self):
        self._now: tuple[Page, str] | None = None
        self._given: tuple[Page, str] | None = None

    def has(self, page: Page) -> bool:
        return self._now is not None and self._now[0] is page and bool(self._now[1])

    def keep(self, page: Page, text: str) -> None:
        self._now = page, text

    def given(self) -> None:
        self._given = self._now

    async def part(self, offset: int, whole: bool) -> tuple[str, str]:
        """The kept text from `offset`, or unless `whole` what changed on a long page; and what the part is."""
        assert self._now is not None  # `keep` came first
        page, text = self._now
        if (
            not whole
            and len(text) > SMALL_CHARS
            and self._given
            and self._given[0] is page
            and (changed := await asyncio.to_thread(changes, self._given[1], text)) is not None
        ):
            return (
                changed or "(nothing)",
                "only what changed since the last snapshot (+ new, - gone); the other refs still hold, browser_read gives the whole page",
            )
        part = text[offset : offset + PAGE_CHARS]
        end = offset + len(part)
        return part, f"next offset: {end}" if end < len(text) else "end of page"
