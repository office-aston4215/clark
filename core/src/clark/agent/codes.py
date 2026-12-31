"""One-time codes a service sends for a sign-in (D-GE): found in the mail and phone notifications an Agent may read, and
typed by Clark as the part `code` of a credential. The value never reaches a model, a tool result or a log; no error
here quotes a message or its sender."""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

import httpx

from clark.common.credentials import CredentialError
from clark.kernel.google import GoogleError, allowed_accounts, api_for, mail_body
from clark.kernel.permissions import allowed_devices

log = logging.getLogger(__name__)

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
WAIT_SECONDS, POLL_SECONDS = 60, 2
FRESH_SECONDS = 300  # a message older than this is not the code just asked for
AHEAD_SECONDS = 120  # how far a phone's or a mail server's clock may run ahead of this one

# "code" alone is in too many messages (a discount code, a QR code)
WORDS = re.compile(
    r"인증\s*(?:번호|코드)|확인\s*코드|보안\s*(?:번호|코드)|일회용|\bOTP\b|\bpasscodes?\b|\bone[- ]time\b|"
    r"\b(?:verification|security|confirmation|authenti\w+|access|login|log-?in|sign-?in|2fa|two-step|sms)\s+(?:codes?|number|pin)\b|"
    r"\bcodes?\s+(?:is|are|to|for)\b|\byour\b[^\n.]{0,40}\bcodes?\b",
    re.IGNORECASE,
)
SPLIT = re.compile(r"(?<![\d-])(\d{3})[ -](\d{3})(?![\d-])")  # "123 456"
# Not a part of a longer number: a phone number, a date, an amount
DIGITS = re.compile(r"(?<!\d)(?<!\d[-.,:/])\d{4,8}(?![-.,:/]?\d)")
MIXED = re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{5,8}\b")
HIDDEN = re.compile(r"sensitive (?:notification )?content hidden|민감한 (?:알림 )?(?:콘텐츠|내용)", re.IGNORECASE)


def extract(text: str) -> str | None:
    """The one-time code in a message that says it carries one, else None. Six digits are the rule; of several numbers
    the one nearest to the words that announce it."""
    text = re.sub(r"https?://\S+", " ", text)
    text = SPLIT.sub(r"\1\2", text)
    words = [m.span() for m in WORDS.finditer(text)]
    if not words:
        return None
    found = list(DIGITS.finditer(text)) or list(MIXED.finditer(text))
    found = [m for m in found if len(m[0]) == 6] or found

    def distance(m: re.Match) -> int:
        return min(m.start() - end if m.start() >= end else start - m.end() for start, end in words)

    return min(found, key=distance)[0] if found else None


@dataclass
class _Message:
    at: float
    source: str  # who sent it: codes of one source replace each other
    text: str


@dataclass
class Codes:
    """The codes one Agent may use: from its permitted Gmail accounts and its permitted devices' notifications."""

    db: object
    agent_row: dict
    api: Callable = api_for
    clock: Callable[[], float] = time.time
    sleep: Callable = asyncio.sleep
    _read: dict[str, _Message] = field(default_factory=dict, repr=False)  # mails already fetched
    _taken: _Message | None = None
    # source -> the time of its last typed code, for the process: a code works once, and a newer one ends the older ones
    USED: ClassVar[dict[str, float]] = {}

    async def take(self, sender: str | None = None) -> str:
        """The newest unused code, waited for up to WAIT_SECONDS. `sender` is a word of the service's name that its
        message shows. Raises CredentialError when none came or two services sent one."""
        accounts, devices = allowed_accounts(self.agent_row), allowed_devices(self.agent_row)
        if not accounts and not devices:
            raise CredentialError("A code needs a permitted Google account or phone to be read from; there is none.")
        end, hidden, failed = self.clock() + WAIT_SECONDS, False, False
        while True:
            left = max(end - self.clock(), 1)
            found, failed = [], False
            for read in [self._notifications(devices), *(self._mails(a) for a in accounts)]:
                try:
                    async with asyncio.timeout(left):  # Google's own retries have no end
                        found += await read
                except (GoogleError, httpx.HTTPError, TimeoutError) as e:
                    failed = True  # the other sources may still have it
                    log.warning("reading mail for a sign-in code failed: %s", type(e).__name__)
            now, codes = self.clock(), []
            for m in found:
                if m.at <= self.USED.get(m.source, 0) or not now - FRESH_SECONDS <= m.at <= now + AHEAD_SECONDS:
                    continue
                hidden = hidden or bool(HIDDEN.search(m.text))
                if sender and sender.casefold() not in f"{m.source}\n{m.text}".casefold():
                    continue
                if code := extract(m.text):
                    codes.append((m, code))
            if codes:
                # the same code by mail and by text message is one code
                newest, code = max(codes, key=lambda c: c[0].at)
                if any(m.source != newest.source and c != code for m, c in codes):
                    raise CredentialError(
                        'More than one service sent a code. Give "from": a word of the right service\'s '
                        "name as its message shows it."
                    )
                self._taken = newest
                return code
            if now >= end:
                break
            await self.sleep(POLL_SECONDS)
        why = (
            " The phone hides codes in its notifications from Clark: use a code by mail or another method."
            if hidden
            else (" Some mail could not be read." if failed else "")
        )
        raise CredentialError(f"No new code came within {WAIT_SECONDS} seconds.{why}")

    def typed(self) -> None:
        """The code of the last `take` is in the field: it is not given again."""
        if self._taken:
            self.USED[self._taken.source] = self._taken.at
            self._taken = None

    async def _notifications(self, devices: list[str]) -> list[_Message]:
        rows = await self.db.select("phone_notifications", in_={"device_id": devices}) if devices else []  # type: ignore[attr-defined]
        return [
            _Message(
                datetime.fromisoformat(r["posted_at"]).timestamp(),
                f"{r['app']} {r['title']}",
                f"{r['title']}\n{r['text']}",
            )
            for r in rows
        ]

    async def _mails(self, account: str) -> list[_Message]:
        api, since = self.api(account), int(self.clock() - FRESH_SECONDS)
        listed = await api.call("GET", GMAIL, params={"q": f"after:{since}", "maxResults": 20})
        out = []
        for ref in listed.get("messages") or []:
            if ref["id"] not in self._read:
                m = await api.call("GET", f"{GMAIL}/{ref['id']}", params={"format": "full"})
                headers = {h["name"].lower(): h["value"] for h in (m.get("payload") or {}).get("headers") or []}
                body = mail_body(m).partition("\n\n")[2]  # without the header lines: their dates are numbers too
                self._read[ref["id"]] = _Message(
                    int(m.get("internalDate", 0)) / 1000,
                    headers.get("from", ""),
                    f"{headers.get('subject', '')}\n{body}",
                )
            out.append(self._read[ref["id"]])
        return out
