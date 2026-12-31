"""What an operation of the browser gives back: an `Answer`, or `Refused`."""

from dataclasses import dataclass


class Refused(Exception):
    """An operation that was not done, or only begun (`effect` "unknown"). `detail` is the page's or the browser's own
    text: outside data."""

    def __init__(self, text: str, code: str, detail: str | None = None, effect: str = "none"):
        super().__init__(text)
        self.text, self.code, self.detail, self.effect = text, code, detail, effect


@dataclass
class Answer:
    """`text` is Clark's own words; `page` is the web's and gets fenced by the tool."""

    text: str
    page: str | None = None
    image: bytes | None = None
