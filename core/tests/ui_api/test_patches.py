"""A watch of an app that takes patches (`ui.Patches`), without the database: what it was sent always adds up to the
whole view, and an app that did not ask gets what it always got."""

import asyncio
import json
import time
import uuid

import pytest

from clark.kernel import owner
from clark.protocol import patch, ui
from clark.ui_api import server, views


class App:
    """The app's end of a watch: the text of each message, and the data they add up to."""

    def __init__(self):
        self.got: list = []
        self.sizes: list[int] = []
        self.data, self.count = None, 0

    async def send(self, text):
        message = ui.api_message.validate_json(text)
        self.got.append(message)
        self.sizes.append(len(text))
        if isinstance(message, ui.Patch):
            assert message.after == self.count
            self.data = patch.applied(self.data, message.edits)
        elif isinstance(message, ui.View) and message.error is None:
            self.data = message.data
        else:
            return
        self.count += 1


async def follow(monkeypatch, reads: list, *, incremental=False, patches=True, seen=lambda app, read: None) -> App:
    """An app watching a view while its reads give `reads` in turn (an exception is raised)."""
    now = reads[0]

    async def read(db, args):
        if isinstance(now, Exception):
            raise now
        return now

    monkeypatch.setattr(views, "VIEWS", {"v": views.ViewSpec(("t",), read, incremental=incremental)})
    api, app = server.Api(None), App()
    task = asyncio.create_task(api._watch(app, ui.Watch(request=uuid.uuid4(), view="v", args={}), patches))  # pyright: ignore[reportArgumentType]
    for now in reads:  # `read` gives it
        api.changed("t")
        for _ in range(10):
            await asyncio.sleep(0)
        seen(app, now)
    assert not task.done()
    task.cancel()
    return app


@pytest.mark.parametrize("seed", range(5))
async def test_after_each_random_change_the_app_holds_the_whole_view(monkeypatch, seed):
    def same(app, read):
        assert json.dumps(app.data) == json.dumps(read)  # the order of keys too

    app = await follow(monkeypatch, patch.changes(seed, 200), seen=same)
    assert {type(m) for m in app.got} == {ui.View, ui.Patch}


async def test_the_whole_view_is_sent_when_a_patch_is_not_clearly_smaller(monkeypatch):
    long = {"text": "x" * 500, "n": 1}
    app = await follow(monkeypatch, [long, long | {"n": 2}, {"text": "y" * 500, "n": 2}])
    assert [m.type for m in app.got] == ["view", "patch", "view"]


async def test_what_edits_cannot_tell_apart_is_sent_whole(monkeypatch):
    text = "x" * 500
    app = await follow(monkeypatch, [{"text": text, "n": 1}, {"text": text, "n": True}, {"n": True, "text": text}])
    assert [m.type for m in app.got] == ["view"] * 3
    assert app.data is not None and app.data["n"] is True and list(app.data) == ["n", "text"]


async def test_the_same_data_is_not_sent_again_and_a_patch_ends_an_error(monkeypatch):
    data = {"text": "x" * 500}
    app = await follow(monkeypatch, [data, dict(data), OSError("down"), data])
    assert [(m.type, bool(getattr(m, "error", None))) for m in app.got] == [
        ("view", False),
        ("view", True),
        ("patch", False),
    ]
    assert app.data == data


def feed(body: str) -> dict:
    items = [{"id": str(n), "at": str(n), "body": body if n == 9 else "x" * 100} for n in range(9, 0, -1)]
    return {"items": items, "state": {"core": "busy"}, "whole": True}


async def test_a_streaming_message_costs_its_new_words_alone(monkeypatch):
    words = [feed("word " * n) for n in range(1, 200)]
    app = await follow(monkeypatch, words, incremental=True)
    assert app.data == words[-1]
    assert [m.type for m in app.got] == ["view"] + ["patch"] * 198
    assert max(app.sizes[1:]) < 200


async def test_an_app_that_did_not_ask_gets_no_patch(monkeypatch):
    plain = await follow(monkeypatch, [{"text": "x" * 500, "n": n} for n in range(3)], patches=False)
    assert [m.type for m in plain.got] == ["view"] * 3
    fed = await follow(monkeypatch, [feed("a"), feed("ab")], incremental=True, patches=False)
    assert [(m.type, len(m.items)) for m in fed.got] == [("feed", 9), ("feed", 1)]


class Socket(App):
    """A connection whose app sends `messages` one by one, then waits."""

    def __init__(self, *messages):
        super().__init__()
        self.messages = [m.model_dump_json() for m in messages]
        self.protocol = self

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        return await asyncio.Event().wait()


class NoDb:
    async def setting(self, key):
        return {}

    async def select(self, table, **kw):
        return []


async def test_the_watches_after_the_message_patches_are_patched(monkeypatch):
    async def claims(*a):
        return {"exp": time.time() + 60}

    async def tombstone(*a):
        pass

    n = 0

    async def read(db, args):
        return {"text": "x" * 500, "n": n}

    monkeypatch.setattr(owner, "claims", claims)
    monkeypatch.setattr(owner, "tombstone", tombstone)
    monkeypatch.setattr(views, "VIEWS", {"v": views.ViewSpec(("t",), read)})
    api = server.Api(NoDb(), seal_key=lambda: "KEY")
    hello = ui.Hello(token="t", device_id=ui.SAMPLE_ID, protocol=ui.UI_PROTOCOL)
    old, new = (ui.Watch(request=uuid.uuid4(), view="v", args={}) for _ in range(2))
    ws = Socket(hello, old, ui.Patches(), new)
    task = asyncio.create_task(api.handler(ws))  # pyright: ignore[reportArgumentType]
    async with asyncio.timeout(5):
        while len(ws.got) < 3:
            await asyncio.sleep(0.01)
        n = 1
        api.changed("t")
        while len(ws.got) < 5:
            await asyncio.sleep(0.01)
    task.cancel()
    assert ws.got[0].patches
    assert {m.request: m.type for m in ws.got[3:]} == {old.request: "view", new.request: "patch"}
