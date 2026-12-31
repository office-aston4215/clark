"""What goes wrong in a browser that several Agents share: calls cut short, dialogs at a bad moment, tabs and a Chrome
that end by themselves. Real Chrome, headless, on local pages."""

import asyncio
import contextlib
import os
import subprocess

import pytest
import pytest_asyncio

from clark.browser import chrome as chrome_module
from clark.browser.answers import Refused
from clark.browser.engine import Engine

pytestmark = pytest.mark.asyncio(loop_scope="module")
PAGES = {
    "/": """<title>Home</title><button onclick="document.title=confirm('Really?')?'yes':'no'">Ask</button>""",
    "/two": "<title>Two</title>Second page",
    "/hover": """<title>Hover</title><button style="margin:200px" onmouseover="this.onmouseover=null;alert('Over')"
      onclick="document.title='clicked'">Here</button>""",
    "/late": """<title>Late</title><button onclick="setTimeout(() => {
      const end = Date.now() + 1500; while (Date.now() < end); confirm('Still there?') }, 300)">Start</button>""",
    "/swaps": """<title>Swaps</title><input aria-label=Name oninput="if (this.value.length > 1) this.remove()">""",
    "/file": "contents",
}


async def _serve(reader, writer):
    path = (await reader.readline()).split()[1].decode().split("?")[0]
    while (await reader.readline()).strip():
        pass
    kind = "text/plain\r\nContent-Disposition: attachment; filename=a.txt" if path == "/file" else "text/html"
    body = PAGES.get(path, "").encode()
    head = f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n"
    writer.write(head.encode() + body)
    with contextlib.suppress(ConnectionError):
        await writer.drain()
    writer.close()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def site():
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    server.close()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def chrome(tmp_path_factory):
    e = Engine(tmp_path_factory.mktemp("profile"), headless=True, public=lambda ip: ip == "127.0.0.1")
    yield e
    await e.close()


@pytest_asyncio.fixture(loop_scope="module")
async def engine(chrome):
    yield chrome
    for tabs in chrome.tabs.values():
        for page in list(tabs.pages):
            await page.close()
    chrome.tabs.clear()


@pytest.fixture(autouse=True)
async def soon():
    """A call that never ends fails its test instead of holding up the file."""
    async with asyncio.timeout(60):
        yield


def ref(answer, label: str) -> str:
    line = next(ln for ln in answer.page.splitlines() if label in ln and "[ref=" in ln)
    return line.split("[ref=")[1].split("]")[0]


async def run(engine, op, agent="a", **args):
    return await asyncio.wait_for(engine.run(agent, op, args), 25)


async def test_a_dialog_ends_with_its_tab(engine, site):
    home = await run(engine, "open", url=site)
    await run(engine, "click", ref=ref(home, "Ask"))
    await run(engine, "tabs", close=1)
    assert "Title: Two" in (await run(engine, "open", url=site + "/two")).page


async def test_two_tabs_with_a_dialog_each_are_answered_in_turn(engine, site):
    await run(engine, "open", url=site)
    await run(engine, "open", url=site, new_tab=True)
    pages = list(engine.tabs["a"].pages)
    for page in pages:
        await page.evaluate("setTimeout(() => document.title = confirm('Really?') ? 'yes' : 'no')")
    await asyncio.sleep(0.5)
    first = await run(engine, "dialog", accept=True)
    assert "dialog" in first.text and first.page == "confirm: Really?"
    await run(engine, "dialog", accept=True)
    assert [await asyncio.wait_for(p.title(), 5) for p in pages] == ["yes", "yes"]


async def test_a_dialog_that_opens_during_a_read_can_be_answered(engine, site):
    page = await run(engine, "open", url=site + "/late")
    clicked = await run(engine, "click", ref=ref(page, "Start"))
    if "dialog" not in clicked.text:
        clicked = await run(engine, "read")
    assert clicked.page == "confirm: Still there?"
    assert "Title: Late" in (await run(engine, "dialog", accept=True)).page


async def test_a_dialog_the_pointer_opens_can_be_answered(engine, site):
    page = await run(engine, "open", url=site + "/hover")
    assert (await run(engine, "click", ref=ref(page, "Here"))).page == "alert: Over"
    assert "Title: clicked" in (await run(engine, "dialog", accept=True)).page


async def test_a_field_that_goes_while_it_is_typed_into_ends_the_typing(engine, site):
    page = await run(engine, "open", url=site + "/swaps")
    with pytest.raises(Refused) as e:
        await run(engine, "type", ref=ref(page, "Name"), text="Clark")
    assert e.value.effect == "unknown"


async def test_a_call_cancelled_while_a_tab_opens_leaves_no_tab_of_nobody(engine, site):
    await run(engine, "open", url=site)
    others = set(engine.chrome.context.pages) - set(engine.tabs["a"].pages)
    for wait in (0.01, 0.02, 0.03, 0.04, 0.06):
        opening = asyncio.create_task(engine.run("a", "open", {"url": site, "new_tab": True}))
        await asyncio.sleep(wait)
        opening.cancel()
        await asyncio.gather(opening, return_exceptions=True)
    await asyncio.sleep(1)
    assert set(engine.chrome.context.pages) - set(engine.tabs["a"].pages) == others


async def close_window(context) -> None:
    """As when the owner closes the window: Chrome ends."""
    gone = asyncio.Event()
    context.on("close", lambda _: gone.set())
    with contextlib.suppress(Exception):  # the connection may end before the answer
        await (await context.browser.new_browser_cdp_session()).send("Browser.close")
    await gone.wait()


def kill_driver() -> None:
    """Playwright's own process, a child of this one."""
    query = f"ParentProcessId={os.getpid()} AND Name='node.exe'"
    command = (
        f'(Get-CimInstance Win32_Process -Filter "{query}").ProcessId | ForEach-Object {{ Stop-Process -Id $_ -Force }}'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", command], check=True, capture_output=True)


async def test_an_owners_step_ends_when_chrome_does(engine, site):
    await run(engine, "open", url=site)
    waiting = asyncio.create_task(engine.run("a", "owner", {"minutes": 1}))
    await asyncio.sleep(1)
    await close_window(engine.chrome.context)
    with pytest.raises(Refused) as e:
        await asyncio.wait_for(waiting, 10)
    assert e.value.code == "closed"


async def test_chrome_that_ends_while_it_starts_is_started_again(engine, site, monkeypatch):
    await run(engine, "open", url=site)
    await close_window(engine.chrome.context)

    async def ends(context):
        monkeypatch.undo()
        await close_window(context)
        return 0

    monkeypatch.setattr(chrome_module, "chrome_pid", ends)
    with contextlib.suppress(Refused):
        await run(engine, "open", url=site)
    assert "Title: Home" in (await run(engine, "open", url=site)).page


@pytest.mark.parametrize("closed_first", [False, True])
async def test_playwrights_process_that_ended_is_started_again(engine, site, closed_first):
    await run(engine, "open", url=site)
    if closed_first:  # no operation will notice before the next start
        await close_window(engine.chrome.context)
    await asyncio.to_thread(kill_driver)
    await asyncio.sleep(0.3)
    with pytest.raises(Refused):
        await run(engine, "open", url=site)
    while True:  # the Chrome of before may still hold the profile for a moment
        with contextlib.suppress(Refused):
            assert "Title: Home" in (await run(engine, "open", url=site)).page
            break
        await asyncio.sleep(0.5)


async def test_the_next_open_works_after_a_tab_crashed(engine, site):
    await run(engine, "open", url=site)
    page, crashed = engine.tabs["a"].current, asyncio.Event()
    page.on("crash", lambda _: crashed.set())
    with contextlib.suppress(Exception):
        await page.goto("chrome://crash")
    await crashed.wait()
    assert "Title: Two" in (await run(engine, "open", url=site + "/two")).page
    assert len(engine.tabs["a"].pages) == 1


async def test_two_agents_never_save_over_each_others_file(engine, site, tmp_path):
    for agent in ("a", "b"):
        await run(engine, "open", agent, url=site + "/file")
    saved = await asyncio.gather(*(run(engine, "download", agent, folder=str(tmp_path)) for agent in ("a", "b")))
    assert len({a.page.splitlines()[0] for a in saved}) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a (2).txt", "a.txt"]


@pytest.fixture
def windows(engine, monkeypatch) -> list[str]:
    """What became of the browser's window, which a headless Chrome has not."""
    seen: list[str] = []

    async def window(page, away):
        assert not page.is_closed()
        seen.append("away" if away else "shown")

    monkeypatch.setattr(engine.chrome, "window", window)
    monkeypatch.setattr(engine, "in_app", lambda: False)
    return seen


async def test_the_window_goes_when_the_owner_closes_the_tab_of_their_step(engine, site, windows):
    await run(engine, "open", url=site)
    windows.clear()  # Chrome may just have started
    step = asyncio.create_task(engine.run("a", "owner", {"minutes": 1}))
    await asyncio.sleep(0.7)
    await engine.tabs["a"].current.close()
    with pytest.raises(Refused, match="closed the tab"):
        await step
    assert windows == ["shown", "away"]


async def test_the_window_goes_after_the_last_of_two_steps(engine, site, windows, monkeypatch):
    for agent in ("a", "b"):
        await run(engine, "open", agent, url=site)
    windows.clear()
    in_window = asyncio.create_task(engine.run("a", "owner", {"minutes": 1}))
    await asyncio.sleep(0.7)
    monkeypatch.setattr(engine, "in_app", lambda: True)
    on_the_page = asyncio.create_task(engine.run("b", "owner", {"minutes": 1}))
    await asyncio.sleep(0.7)
    for agent, step, seen in (("a", in_window, ["shown"]), ("b", on_the_page, ["shown", "away"])):
        await engine.tabs[agent].current.goto(site + "/two")
        assert "moved on" in (await step).text
        assert windows == seen


async def test_an_owners_step_ends_when_playwrights_process_does(engine, site):
    await run(engine, "open", url=site)
    waiting = asyncio.create_task(engine.run("a", "owner", {"minutes": 1}))
    await asyncio.sleep(1)
    await asyncio.to_thread(kill_driver)
    with pytest.raises(Refused) as e:
        await asyncio.wait_for(waiting, 10)
    assert e.value.code == "closed"
