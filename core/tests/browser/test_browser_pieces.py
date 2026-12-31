"""The parts of the browser's engine, each alone: no Chrome."""

import asyncio

import pytest

from clark.browser import hand
from clark.browser.answers import Refused
from clark.browser.reading import PAGE_CHARS, Reading
from clark.browser.tabs import Tabs


async def test_the_pointer_goes_on_from_where_it_was(monkeypatch):
    monkeypatch.setattr(hand.asyncio, "sleep", lambda _, real=asyncio.sleep: real(0))
    moves = []

    class Page:
        mouse = property(lambda self: self)

        async def move(self, x, y):
            moves.append((x, y))

    class Target:
        def __init__(self):
            self.box: dict | None = {"x": 100, "y": 200, "width": 50, "height": 20}

        async def scroll_into_view_if_needed(self):
            pass

        async def bounding_box(self):
            return self.box

    own, target = hand.Hand(), Target()
    at = await own.glide(Page(), target)
    assert moves[-1] == own.at == (100 + at["x"], 200 + at["y"]) and 0 < at["x"] < 50 and 0 < at["y"] < 20
    target.box, before = None, own.at
    assert await own.glide(Page(), target) is None and own.at == before  # an element with no box: it stays


class FakePage:
    """A tab's events, sent by the test."""

    def __init__(self):
        self.on_event = {}

    def on(self, name, handler):
        self.on_event[name] = handler

    def send(self, name, what=None):
        self.on_event[name](what)


class FakeDialog:
    type, message, default_value = "confirm", "Really?", ""

    def __init__(self, page):
        self.page = page


async def test_an_agent_sees_the_tab_that_opened_last_and_the_one_before_when_it_closes():
    tabs, first, second, popped = Tabs(), FakePage(), FakePage(), []
    tabs.adopt(first, bool, popped.append)
    first.send("popup", second)
    assert popped == [second] and tabs.page() is second
    second.send("close")
    assert tabs.page() is first
    first.send("close")
    with pytest.raises(Refused, match="no open tab"):
        tabs.page()


async def test_an_action_a_dialog_holds_up_goes_on_after_it():
    tabs, page, answered, ended = Tabs(), FakePage(), asyncio.Event(), []
    tabs.adopt(page, bool, bool)

    async def action():
        page.send("dialog", FakeDialog(page))
        await answered.wait()
        ended.append(True)

    dialog = await tabs.act(action())
    assert dialog is not None and dialog is tabs.dialog and tabs.acting is not None and not ended
    with pytest.raises(Refused, match="waits on a dialog"):
        tabs.page()
    answered.set()
    await tabs.acting
    assert ended


async def test_an_offset_pages_through_the_last_read_of_the_same_tab_and_changes_are_told_against_the_last_given():
    reading, page, other = Reading(), FakePage(), FakePage()
    lines = [f"- item {i} [ref=e{i}]" for i in range(2000)]
    reading.keep(page, "\n".join(lines))
    assert reading.has(page) and not reading.has(other)
    first, note = await reading.part(0, whole=True)
    assert note == f"next offset: {PAGE_CHARS}" and len(first) == PAGE_CHARS
    assert (await reading.part(PAGE_CHARS, whole=True))[1] == "end of page"
    assert (await reading.part(0, whole=False))[1] == note  # nothing was given yet: whole
    reading.given()
    reading.keep(page, "\n".join([*lines, "- item new"]))
    assert (await reading.part(0, whole=False))[0] == "+ - item new"
    reading.keep(other, "\n".join([*lines, "- item new"]))
    assert "only what changed" not in (await reading.part(0, whole=False))[1]
