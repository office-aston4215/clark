"""The Browser page's side of Clark's browser against real Chrome, headless, with a stand-in for the app."""

import asyncio
import base64
import json

import pytest
import pytest_asyncio

from clark.browser import live
from clark.browser.engine import Engine
from clark.browser.tabs import Tabs

pytestmark = pytest.mark.asyncio(loop_scope="module")
PAGE = """data:text/html,<title>One</title><body style='margin:0;background:red;height:3000px'>
<input id=i style='position:absolute;left:100px;top:100px;width:300px;height:60px'>"""


class App:
    """The app's end of the channel."""

    def __init__(self):
        self.tabs, self.frames, self.sign_ins = [], [], []

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=2**26)
        self.port = self.server.sockets[0].getsockname()[1]

    async def connect(self):
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def _serve(self, reader, writer):
        self.writer = writer
        assert json.loads(await reader.readline()) == {"type": "browser"}
        while line := await reader.readline():
            m = json.loads(line)
            if m["type"] == "tabs":
                self.tabs = m["tabs"]
            elif m["type"] == "signin":
                self.sign_ins.append((m["site"], m["user"], m["password"]))
            else:
                self.frames.append(m)

    def tell(self, **m):
        self.writer.write(json.dumps(m).encode() + b"\n")


async def until(ok, seconds=10):
    async with asyncio.timeout(seconds):
        while not (r := ok()) and not (asyncio.iscoroutine(r) and await r):
            await asyncio.sleep(0.05)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def chrome(tmp_path_factory):
    """One Chrome for the file: on a loaded PC Windows takes up to minutes to end its processes."""
    engine = Engine(tmp_path_factory.mktemp("profile"), headless=True, public=lambda ip: ip != "10.0.0.1")
    yield engine
    await engine.close()


@pytest_asyncio.fixture(loop_scope="module")
async def both(chrome, monkeypatch):
    monkeypatch.setattr(live, "LOOK_SECONDS", 0.2)
    engine, app = chrome, App()
    await app.start()
    task = asyncio.create_task(live.Live(engine, app.connect).run())
    yield engine, app
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    app.server.close()
    for tabs in engine.tabs.values():
        for page in list(tabs.pages):
            await page.close()
    engine.tabs.clear()


async def test_the_owner_sees_and_uses_an_agents_tab(both):
    engine, app = both
    await until(engine.in_app)
    tabs = engine.tabs.setdefault("mail", Tabs())
    page = await engine._new_tab(tabs)
    await page.goto(PAGE)
    await until(lambda: app.tabs and app.tabs[0]["title"] == "One")
    tab = app.tabs[0]["id"]
    assert app.tabs == [{"id": tab, "agent": "mail", "title": "One", "url": page.url, "step": None}] and not app.frames

    app.tell(type="watch", tab=tab, ratio=0.5)
    await until(lambda: app.frames)
    assert app.frames[0]["tab"] == tab and base64.b64decode(app.frames[0]["jpeg"])[:2] == b"\xff\xd8"
    assert await page.evaluate("[innerWidth, innerHeight]") == [1280, 640]

    at = {"tab": tab, "x": 200 / 1280, "y": 130 / 640}
    app.tell(type="mouse", kind="down", button="left", clicks=1, **at)
    app.tell(type="mouse", kind="up", button="left", clicks=1, **at)
    app.tell(type="compose", tab=tab, text="하")
    app.tell(type="text", tab=tab, text="한")
    app.tell(type="text", tab=tab, text="글x")
    app.tell(type="key", tab=tab, key="Backspace")
    app.tell(type="key", tab=tab, key="NoSuchKey")  # refused, and the next one still works
    app.tell(type="mouse", kind="wheel", dx=0, dy=400, **at)

    async def typed(want):
        async with asyncio.timeout(10):
            while (now := await page.evaluate("[document.getElementById('i').value, scrollY]")) != want:
                await asyncio.sleep(0.05)
        return now

    assert await typed(["한글", 400])
    app.tell(type="act", tab=tab, act="go", url="http://10.0.0.1/")  # as for the Agent
    app.tell(type="act", tab=tab, act="go", url="file:///C:/Windows/win.ini")
    app.tell(type="watch", tab=None)
    await until(lambda: not engine.tabs["mail"].pages[0].url.startswith("file:"))
    app.tell(type="act", tab=tab, act="close")
    await until(lambda: app.tabs == [])
    assert tabs.pages == []


async def test_the_app_comes_back_while_the_tab_it_watched_waits_on_a_dialog(both):
    engine, app = both
    await until(engine.in_app)
    tabs = engine.tabs.setdefault("mail", Tabs())
    page = await engine._new_tab(tabs)
    await page.goto(PAGE)
    size = await page.evaluate("[innerWidth, innerHeight]")
    await until(lambda: app.tabs)
    app.tell(type="watch", tab=app.tabs[0]["id"], ratio=1.5)
    await until(lambda: app.frames)
    await page.evaluate("setTimeout(() => confirm('Really?'))")
    await until(lambda: tabs.dialog)
    app.tabs = []
    app.writer.close()
    await until(lambda: app.tabs)  # told again, over a new connection
    await tabs.dialog.accept()
    tabs.dialogs.clear()

    async with asyncio.timeout(10):  # the watched size goes once the page can answer
        while await page.evaluate("[innerWidth, innerHeight]") != size:
            await asyncio.sleep(0.05)


async def _two_tabs(engine, app):
    """Two tabs of an Agent and their ids; the app watches the first, which waits on a dialog."""
    await until(engine.in_app)
    tabs = engine.tabs.setdefault("mail", Tabs())
    pages = [await engine._new_tab(tabs) for _ in range(2)]
    for page in pages:
        await page.goto(PAGE)
    await until(lambda: len(app.tabs) == 2)
    ids = [t["id"] for t in app.tabs]
    app.tell(type="watch", tab=ids[0], ratio=0.5)
    await until(lambda: app.frames)
    await pages[0].evaluate("setTimeout(() => confirm('Really?'))")
    await until(lambda: tabs.dialog)
    return tabs, pages, ids


@pytest.mark.parametrize("reconnected", [False, True])
async def test_a_watch_asked_for_behind_a_dialog_starts_once_it_is_answered(both, monkeypatch, reconnected):
    engine, app = both
    monkeypatch.setattr(live, "INPUT_SECONDS", 0.5)  # what an input may take is long over when the answer comes
    tabs, pages, ids = await _two_tabs(engine, app)
    if reconnected:
        app.tabs = []
        app.writer.close()
        await until(lambda: app.tabs)
    app.tell(type="watch", tab=ids[0], ratio=1.5)
    await asyncio.sleep(1.5)
    app.frames.clear()
    await tabs.dialog.accept()
    tabs.dialogs.clear()
    await until(lambda: app.frames)
    async with asyncio.timeout(5):
        while await pages[0].evaluate("[innerWidth, innerHeight]") != [1280, 1920]:
            await asyncio.sleep(0.05)
    await asyncio.sleep(0.5)  # nor does the look before it take the size away again
    assert await pages[0].evaluate("[innerWidth, innerHeight]") == [1280, 1920]


async def test_leaving_a_tab_behind_a_dialog_holds_up_nothing(both):
    engine, app = both
    tabs, _, ids = await _two_tabs(engine, app)
    app.tell(type="watch", tab=None)
    app.tell(type="watch", tab=ids[1], ratio=0.5)
    await until(lambda: any(f["tab"] == ids[1] for f in app.frames), 3)  # INPUT_SECONDS is 5
    await tabs.dialog.accept()
    tabs.dialogs.clear()


async def test_a_click_does_not_wait_behind_the_pointers_moves(monkeypatch, tmp_path):
    done, inputs = [], asyncio.Queue()

    async def do(message):
        done.append((message["kind"], message["x"]))

    watcher = live.Live(Engine(tmp_path))
    monkeypatch.setattr(watcher, "_do", do)
    for kind, x in (("move", 1), ("move", 2), ("down", 3), ("move", 4), ("move", 5)):
        inputs.put_nowait({"type": "mouse", "kind": kind, "x": x})
    task = asyncio.create_task(watcher._work(inputs))
    await until(lambda: len(done) == 2)
    task.cancel()
    assert done == [("down", 3), ("move", 5)]


async def test_the_owners_step_is_on_the_page_and_falls_back_to_the_window(both, monkeypatch):
    engine, app = both
    await until(engine.in_app)
    windows = []

    async def window(page, away):
        windows.append(away)

    monkeypatch.setattr(engine.chrome, "window", window)
    await engine.run("mail", "tabs", {})
    page = await engine._new_tab(engine.tabs["mail"])
    windows.clear()
    waiting = asyncio.create_task(engine.run("mail", "owner", {"minutes": 1, "step": "Approve it."}))
    await until(lambda: app.tabs and app.tabs[0]["step"] == "Approve it.")
    assert windows == []
    app.server.close()
    app.writer.close()  # the app ends: the step must still be seen
    await until(lambda: windows == [False])
    await page.goto("data:text/html,<title>Done</title>")
    assert "moved on" in (await waiting).text and windows == [False, True] and engine.tabs["mail"].waiting is None


FORM = "<body style='margin:0'><form action='{to}'>{fields}<button style='position:absolute;left:0;top:300px;width:200px;height:50px'>Go</button></form>"
USER, PASSWORD = "<input name=id autocomplete=username>", "<input id=p name=pw type=password>"
PAGES = {
    "/both": FORM.format(to="/wrong", fields="<input name=find value=shoes>" + USER + PASSWORD),
    "/wrong": "No. " + FORM.format(to="/in", fields=USER + PASSWORD),
    "/in": "<title>In</title>Welcome<input name=q>",
    "/first": FORM.format(to="/second", fields="<input type=email name=mail>"),
    "/second": FORM.format(to="/code", fields=PASSWORD),
    "/code": FORM.format(to="/in", fields="<input name=otp type=password>"),
    "/shows": FORM.format(to="/in", fields=USER + PASSWORD) + "<script>p.oninput=()=>p.type='text'</script>",
}


async def _site(reader, writer):
    path = (await reader.readline()).split()[1].decode().split("?")[0]
    while (await reader.readline()).strip():
        pass
    body = f"<!doctype html>{PAGES.get(path, '')}".encode()
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body)
        + body
    )
    await writer.drain()
    writer.close()


async def test_a_sign_in_by_the_owner_is_told_once_the_site_lets_them_in(both, caplog):
    engine, app = both
    server = await asyncio.start_server(_site, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    await until(engine.in_app)
    tabs = engine.tabs.setdefault("mail", Tabs())
    page = await engine._new_tab(tabs)
    await until(lambda: app.tabs)
    tab = app.tabs[0]["id"]

    async def sent(where):
        async with asyncio.timeout(10):
            while not page.url.startswith(base + where):
                await asyncio.sleep(0.05)
        await page.wait_for_load_state()

    def enter(click=False):
        if click:
            app.tell(type="mouse", tab=tab, kind="down", button="left", clicks=1, x=50 / 1280, y=325 / 800)
            app.tell(type="mouse", tab=tab, kind="up", button="left", clicks=1, x=50 / 1280, y=325 / 800)
        else:
            app.tell(type="key", tab=tab, key="Enter")

    async def fill(**fields):
        for name, value in fields.items():
            await page.focus(f"[name={name}]")
            await page.keyboard.insert_text(value)

    await page.goto(base + "/both")
    await fill(id="me", pw="typo")
    enter()
    await sent("/wrong")
    await page.goto(base + "/in")
    await asyncio.sleep(1)
    assert app.sign_ins == []  # plain http counts only in the tests, and a refused one asks again
    engine.insecure = True
    try:
        await page.goto(base + "/both")
        await fill(id="me", pw="typo")
        enter()
        await sent("/wrong")
        await asyncio.sleep(1)
        assert app.sign_ins == []
        await fill(id="me", pw="s3cret-A")
        enter()
        await until(lambda: app.sign_ins)
        assert app.sign_ins == [("127.0.0.1", "me", "s3cret-A")]

        await page.goto(base + "/first")  # the name, the password and a code on three pages, by clicks
        await fill(mail="me@example.com")
        enter(click=True)
        await sent("/second")
        await fill(pw="s3cret-B")
        enter(click=True)
        await sent("/code")
        await fill(otp="123456")
        await asyncio.sleep(1)
        assert len(app.sign_ins) == 1
        enter(click=True)
        await until(lambda: len(app.sign_ins) == 2)
        assert app.sign_ins[1] == ("127.0.0.1", "me@example.com", "s3cret-B")

        await page.goto(base + "/shows")  # a password made visible is no page that let them in
        await fill(id="me", pw="s3cret-C")
        app.tell(type="mouse", tab=tab, kind="down", button="left", clicks=1, x=0.9, y=0.9)
        await asyncio.sleep(1.2)
        assert len(app.sign_ins) == 2
        enter(click=True)
        await until(lambda: len(app.sign_ins) == 3)
        assert app.sign_ins[2] == ("127.0.0.1", "me", "s3cret-C")

        await page.goto(base + "/both")  # Clark's own typing is stored already
        await fill(id="me", pw="s3cret-D")
        await page.evaluate("document.querySelector('#p').setAttribute('data-clark-filled', '')")
        enter()
        await sent("/wrong")
        await page.goto(base + "/in")
        await asyncio.sleep(1)
        assert len(app.sign_ins) == 3 and "s3cret" not in caplog.text
    finally:
        engine.insecure = False
        server.close()
