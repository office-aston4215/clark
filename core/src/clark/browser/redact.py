"""Keeps sign-in values out of everything the browser gives back: pages echo what was typed into them (an accessibility
snapshot prints a password field's value), and an Agent must never read it."""

import json
import re
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

HIDDEN = "[hidden]"
# Fields whose value is never read out or photographed, whoever typed it: Clark, the owner or Chrome.
SENSITIVE = ", ".join(
    [
        "[data-clark-filled]",
        "input[type=password]",
        "input[autocomplete~=one-time-code]",
        "input[autocomplete~=current-password]",
        "input[autocomplete~=new-password]",
        *(
            f"input[{attr}*='{word}' i]"
            for attr in ("name", "id")
            for word in ("otp", "passcode", "passwd", "password", "verif", "2fa", "mfa")
        ),
    ]
)
# A snapshot line that carries a field's value: `- textbox "Code" [ref=e4]: "123456"`, or `- text: 123456` below a
# field that also has a placeholder.
_VALUE_LINE = re.compile(r"^(\s*- (?:textbox|searchbox|spinbutton|combobox|text)\b.*?: )(.+)$")


def _forms(value: str) -> set[str]:
    """`value` as a page, a URL or a snapshot may write it."""
    plain = {value, value.strip(), " ".join(value.split())}
    return {
        f
        for v in plain
        for f in (
            v,
            json.dumps(v, ensure_ascii=False)[1:-1],
            json.dumps(v)[1:-1],
            quote(v, safe=""),
            quote(v),
            quote_plus(v),
        )
    } - {""}


class Redactor:
    """The values Clark typed since the process started, taken out of any text. `user` names are matched as whole
    words: a short one is part of many others."""

    def __init__(self):
        self._values: dict[str, bool] = {}  # form -> whole words only
        self._pattern: re.Pattern | None = None

    def add(self, value: str, part: str) -> None:
        for form in _forms(value):
            self._values[form] = self._values.get(form, True) and part == "user"
        longest_first = sorted(self._values, key=len, reverse=True)
        self._pattern = re.compile(
            "|".join(rf"(?<!\w){re.escape(f)}(?!\w)" if self._values[f] else re.escape(f) for f in longest_first)
        )

    def holds(self, text: str) -> bool:
        """`text` shows a password or code Clark typed (a user name does not count)."""
        return any(form in text for form, word in self._values.items() if not word)

    def clean(self, text: str) -> str:
        return self._pattern.sub(HIDDEN, text) if self._pattern else text


def hide_fields(snapshot: str, values: Iterable[str]) -> str:
    """`snapshot` with the lines that print one of `values` (what the SENSITIVE fields hold now) emptied. Line by line,
    not everywhere: a code split over boxes gives values of one digit."""
    forms = {f for v in values for f in _forms(v)}
    if not forms:
        return snapshot
    lines = snapshot.split("\n")
    for i, line in enumerate(lines):
        if (m := _VALUE_LINE.match(line)) and {m[2], m[2].strip('"')} & forms:
            lines[i] = m[1] + HIDDEN
    return "\n".join(lines)
