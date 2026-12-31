"""The engine against real Chrome, headless and with a throwaway profile, on pages this file serves. The window, focus
and owner steps need a desktop: test_browser_window.py."""

import asyncio
import contextlib
import http.server
import itertools
import math
import threading
import time

import pytest
import pytest_asyncio

from clark.browser import downloads, reading
from clark.browser import tabs as tabs_module
from clark.browser.answers import Refused
from clark.browser.chrome import viewer
from clark.browser.downloads import PdfFile
from clark.browser.engine import Engine
from clark.browser.hand import curve
from clark.browser.reading import changes
from clark.common.credentials import Entry, Totp

pytestmark = pytest.mark.asyncio(loop_scope="module")

PASSWORD, USER = 'p4"ss\\wörd & more', "kimty"
LOGIN = """<title>Sign in</title><form method=get action=/in>
<input name=u aria-label=User><input name=p type=password aria-label=Pass placeholder="your password">
<input name=code aria-label=Code autocomplete=one-time-code><input name=note aria-label=Note>
<button type=button onclick="p.type='text';out.textContent=p.value">Show</button><button>Go</button><p id=out></p></form>
<script>const p=document.forms[0].p</script>"""
PAGES = {
    "/": """<title>Home</title><h1>Hello</h1><a href=/two>Two</a> <a href=/two target=_blank>Two in a tab</a>
      <button onclick="document.title=confirm('Really?')?'yes':'no'">Ask</button><a href=/file>Get it</a>
      <select aria-label=Color><option>Red<option>Blue</select><input type=file aria-label=File
      onchange="document.title=this.files[0].name"><a href=http://10.0.0.1/>Router</a>""",
    "/two": "<title>Two</title><p>Second page</p>",
    "/moves": """<title>Moves</title><script>let n = 0; onmousemove = () => n++</script>
      <button style="margin:300px 0 0 500px;width:120px;height:40px" onclick="document.title = 'moves ' + n">Here</button>""",
    "/login": LOGIN,
    "/frame": "<title>Outer</title><iframe src='http://localhost:PORT/login'></iframe>",
    "/boxes": "<title>Code</title><form>"
    + "".join(f"<input maxlength=1 aria-label=Digit{i}>" for i in range(6))
    + """</form>
      <script>const b=[...document.querySelectorAll('input')];b.forEach((e,i)=>e.oninput=()=>b[i+1]?.focus())</script>""",
    "/long": "<title>Long</title>" + "".join(f"<p>line {i} of a long page</p>" for i in range(3000)),
    "/busy": """<title>Busy</title><p id=out>none</p><button onclick="fetch('/slow').then(r => r.text()).then(t => out.textContent = t)">Fetch</button>
      <button onclick="out.innerHTML = '<img src=/slow.svg>'">Picture</button><script>if (location.search) setInterval(() => fetch('/tick'), 100)</script>""",
    "/list": '<title>List</title><p id=out>none</p><form><input name=p type=password aria-label=Pass><button type=button onclick="out.textContent = p.value">Show</button></form>'
    "<button onclick=\"out.textContent = 'chosen'\">Choose</button><ul>"
    + "".join(f"<li><a href=/{i}>entry {i}</a></li>" for i in range(300))
    + "</ul>",
}


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/away.pdf":  # a PDF that moved to the owner's own network
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.1/doc.pdf")
            self.end_headers()
            return
        if path.startswith("/slow"):
            time.sleep(0.8)
        self.send_response(200)
        if path == "/slow.svg":
            self.send_header("Content-Type", "image/svg+xml")
            self.end_headers()
            self.wfile.write(b'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="30"/>')
            return
        if path == "/doc.pdf":
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(b"%PDF-1.4\n%%EOF")
            return
        if path == "/file":
            self.send_header("Content-Disposition", 'attachment; filename="re:port.txt"')
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        body = f"<title>In</title><p>Welcome {self.path}</p>" if path == "/in" else PAGES.get(path, "contents")
        self.wfile.write(body.replace("PORT", str(self.server.server_port)).encode())

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def chrome(tmp_path_factory):
    """One Chrome for the file: its start and its end take seconds."""
    entry = Entry(USER, PASSWORD, Totp("JBSWY3DPEHPK3PXP"))
    e = Engine(
        tmp_path_factory.mktemp("profile"),
        headless=True,
        public=lambda ip: ip in ("127.0.0.1", "::1"),
        entry=lambda name: entry if name == "k" else None,
    )
    yield e
    await e.close()


@pytest_asyncio.fixture(loop_scope="module")
async def engine(chrome):
    chrome.insecure = True
    yield chrome
    for tabs in chrome.tabs.values():
        for page in list(tabs.pages):
            await page.close()
    chrome.tabs.clear()


def ref(answer, label: str) -> str:
    """The ref of the first snapshot line that holds `label`."""
    line = next(ln for ln in answer.page.splitlines() if label in ln and "[ref=" in ln)
    return line.split("[ref=")[1].split("]")[0]


async def close_window(engine) -> None:
    """As when the owner closes the window: Chrome ends."""
    browser, gone = engine.chrome.context.browser, asyncio.Event()
    browser.on("disconnected", lambda _: gone.set())
    with contextlib.suppress(Exception):  # the connection may end before the answer
        await (await browser.new_browser_cdp_session()).send("Browser.close")
    await gone.wait()


async def refused(engine, op, code, **args) -> Refused:
    with pytest.raises(Refused) as e:
        await engine.run("a", op, args)
    assert e.value.code == code, e.value.text
    return e.value


async def test_browsing(engine, site, tmp_path):
    await refused(engine, "read", "no_tab")
    home = await engine.run("a", "open", {"url": site})
    assert "Title: Home" in home.page and 'heading "Hello"' in home.page
    two = await engine.run("a", "click", {"ref": ref(home, 'link "Two"')})
    assert "Second page" in two.page
    assert "Second page" in (await engine.run("a", "read", {"plain": True})).page
    assert "Tab 2 of 2" in (await engine.run("a", "open", {"url": site, "new_tab": True})).text
    # a link that opens a tab: the new one is current
    home = await engine.run("a", "read", {})
    popped = await engine.run("a", "click", {"ref": ref(home, "Two in a tab")})
    assert "new tab" in popped.text and "Title: Two" in popped.page
    assert "(current): " in (await engine.run("a", "tabs", {"select": 2, "close": 3})).page
    # a list, a file field
    home = await engine.run("a", "read", {})
    await engine.run("a", "type", {"ref": ref(home, "Color"), "text": "Blue"})
    file = tmp_path / "up.txt"
    file.write_text("x")
    assert "Title: up.txt" in (await engine.run("a", "upload", {"ref": ref(home, "File"), "paths": [str(file)]})).page
    # another Agent has its own tabs
    with pytest.raises(Refused, match="no open tab"):
        await engine.run("b", "read", {})


async def test_the_answer_has_what_a_later_request_brings(engine, site):
    page = await engine.run("a", "open", {"url": site + "/busy"})
    await asyncio.sleep(0.8)  # the page is at rest: "networkidle" has come and would not come again
    assert "contents" in (await engine.run("a", "click", {"ref": ref(page, "Fetch")})).page
    await engine.run("a", "click", {"ref": ref(page, "Picture")})
    await engine.run("a", "screenshot", {})
    assert await engine.tabs["a"].current.evaluate("document.images[0].naturalWidth") == 30


async def test_a_page_that_polls_is_not_waited_for_to_the_end(engine, site, monkeypatch):
    monkeypatch.setattr(tabs_module, "SETTLE_SECONDS", 60)
    async with asyncio.timeout(20):
        page = await engine.run("a", "open", {"url": site + "/busy?polls"})
        assert "contents" in (await engine.run("a", "click", {"ref": ref(page, "Fetch")})).page


async def test_an_action_on_a_long_page_tells_what_it_changed(engine, site):
    page = await engine.run("a", "open", {"url": site + "/list"})
    chosen = await engine.run("a", "click", {"ref": ref(page, "Choose")})
    assert "only what changed" in chosen.text and "entry 7" not in chosen.page
    assert any(ln.startswith("+ ") and "chosen" in ln for ln in chosen.page.splitlines())
    assert "entry 7" in (await engine.run("a", "read", {})).page  # a read is always whole
    await engine.run(
        "a", "credential", {"ref": ref(page, '"Pass"'), "name": "k", "part": "password", "sites": ["127.0.0.1"]}
    )
    shown = await engine.run("a", "click", {"ref": ref(page, "Show")})
    assert "only what changed" in shown.text and "[hidden]" in shown.page and "wörd" not in shown.page
    moved = await engine.run("a", "click", {"ref": ref(page, '"entry 7"')})
    assert "contents" in moved.page and "only what changed" not in moved.text  # another page: whole


async def test_changes_name_the_lines_above_them():
    before = "\n".join(["- list [ref=e1]:", *(f"  - item {i} [ref=e{i + 2}]" for i in range(50))])
    after = before.replace("  - item 40 [ref=e42]", '  - item 40 [ref=e42]:\n    - button "New" [ref=e99]')
    assert changes(before, after) == (
        '-   - item 40 [ref=e42]\n  - list [ref=e1]:\n+   - item 40 [ref=e42]:\n+     - button "New" [ref=e99]'
    )
    assert changes(before, before) == "" and changes("- other", after) is None


async def test_dialog_holds_the_click_until_it_is_answered(engine, site):
    home = await engine.run("a", "open", {"url": site})
    asked = await engine.run("a", "click", {"ref": ref(home, "Ask")})
    assert asked.page == "confirm: Really?" and "dialog" in asked.text
    await refused(engine, "read", "dialog_open")
    assert "Title: yes" in (await engine.run("a", "dialog", {"accept": True})).page


async def test_download_is_saved_under_a_safe_new_name(engine, site, tmp_path):
    home = await engine.run("a", "open", {"url": site})
    assert "download started (number 1)" in (await engine.run("a", "click", {"ref": ref(home, "Get it")})).text
    for name in ("re_port.txt", "re_port (2).txt"):
        saved = await engine.run("a", "download", {"folder": str(tmp_path / "d")})
        assert name in saved.page and (tmp_path / "d" / name).read_text() == "contents"
    # the viewer's
    assert "download started (number 2)" in (await engine.run("a", "open", {"url": site + "/doc.pdf"})).text
    assert "doc.pdf" in (await engine.run("a", "download", {"folder": str(tmp_path)})).page
    assert (tmp_path / "doc.pdf").read_bytes() == b"%PDF-1.4\n%%EOF"
    await refused(engine, "download", "not_found", folder=str(tmp_path), number=5)


async def test_a_pdf_is_not_fetched_from_where_its_address_moved_unless_that_is_public(
    engine, site, tmp_path, monkeypatch
):
    await engine.run("a", "open", {"url": site})
    with pytest.raises(Refused) as no:
        await PdfFile(engine.chrome.context, site + "/away.pdf", engine.public).save_as(tmp_path / "x.pdf")
    assert no.value.code == "url_refused" and not (tmp_path / "x.pdf").exists()
    with pytest.raises(Exception, match="larger than"):
        monkeypatch.setattr(downloads, "PDF_BYTES", 4)
        await PdfFile(engine.chrome.context, site + "/doc.pdf", engine.public).save_as(tmp_path / "x.pdf")
    assert not (tmp_path / "x.pdf").exists()


async def test_credentials_never_come_back(engine, site):
    page = await engine.run("a", "open", {"url": site + "/login"})
    sites = ["127.0.0.1"]
    said = []
    for label, part in (("User", "user"), ("Pass", "password"), ("Code", "totp")):
        said.append(
            await engine.run(
                "a", "credential", {"ref": ref(page, f'"{label}"'), "name": "k", "part": part, "sites": sites}
            )
        )
    frame = engine.tabs["a"].current
    held = await frame.evaluate("[...document.querySelectorAll('input')].map(e => e.value)")
    assert held[0] == USER and held[1] == PASSWORD and held[2].isdigit()  # typed, whole
    said.append(await engine.run("a", "read", {}))
    said.append(await engine.run("a", "click", {"ref": ref(page, "Show")}))  # the page prints it as text
    said.append(await engine.run("a", "read", {"plain": True}))
    said.append(await engine.run("a", "click", {"ref": ref(page, "Go")}))  # and puts it in the address
    said.append(await engine.run("a", "tabs", {}))
    assert "Welcome" in said[-2].page
    text = "\n".join(f"{a.text}\n{a.page}" for a in said)
    for secret in (PASSWORD, "ss\\", "wörd", "w%C3%B6rd", held[2]):
        assert secret not in text
    assert "[hidden]" in text


async def test_what_the_owner_typed_is_hidden_too(engine, site):
    await engine.run("a", "open", {"url": site + "/login"})
    page = engine.tabs["a"].current
    await page.fill("[name=p]", "the owner's own")
    await page.fill("[name=code]", "493027")
    await page.fill("[name=note]", "plain note")
    text = (await engine.run("a", "read", {})).page
    assert "owner's own" not in text and "493027" not in text and "plain note" in text


async def test_credential_refusals_type_nothing(engine, site):
    page = await engine.run("a", "open", {"url": site + "/login"})
    good = {"name": "k", "part": "password", "sites": ["127.0.0.1"]}
    await refused(engine, "credential", "wrong_site", **good | {"ref": ref(page, '"Pass"'), "sites": ["bank.example"]})
    # it would be readable there
    await refused(engine, "credential", "wrong_field", **good | {"ref": ref(page, '"Note"')})
    await refused(engine, "credential", "not_found", **good | {"ref": ref(page, '"Pass"'), "name": "other"})
    engine.insecure = False
    await refused(engine, "credential", "wrong_site", **good | {"ref": ref(page, '"Pass"')})  # http
    assert await engine.tabs["a"].current.evaluate("[...document.querySelectorAll('input')].every(e => !e.value)")


async def test_the_fields_own_frame_decides_the_site(engine, site):
    """The page around a frame is on 127.0.0.1, the field's own on localhost."""
    page = await engine.run("a", "open", {"url": site + "/frame"})
    args = {"ref": ref(page, '"Pass"'), "name": "k", "part": "password"}
    await refused(engine, "credential", "wrong_site", **args, sites=["127.0.0.1"])
    assert "Typed the password" in (await engine.run("a", "credential", {**args, "sites": ["localhost"]})).text


async def test_only_public_web_addresses(engine, site):
    for url in ("file:///C:/Windows/win.ini", "chrome://settings/passwords", "javascript:1", "http://a:b@example.com/"):
        await refused(engine, "open", "invalid_arguments", url=url)
    await refused(engine, "open", "url_refused", url="http://192.168.0.1/")
    await engine.run("a", "open", {"url": site})
    page = engine.tabs["a"].current
    await page.goto("chrome://version")  # however it got there
    await refused(engine, "read", "url_refused")
    await refused(engine, "screenshot", "url_refused")


async def test_long_page_comes_in_parts(engine, site):
    first = await engine.run("a", "open", {"url": site + "/long"})
    offset = int(first.text.split("next offset: ")[1].rstrip("."))
    rest = await engine.run("a", "read", {"offset": offset})
    assert "line 0 of" in first.page and "line 0 of" not in rest.page and "line 900 of" in rest.page + first.page


async def test_a_secret_cut_by_the_end_of_a_part_stays_hidden(engine, site, monkeypatch):
    page = await engine.run("a", "open", {"url": site + "/login"})
    await engine.run(
        "a", "credential", {"ref": ref(page, '"Pass"'), "name": "k", "part": "password", "sites": ["127.0.0.1"]}
    )
    await engine.run("a", "click", {"ref": ref(page, "Show")})
    monkeypatch.setattr(reading, "PAGE_CHARS", 10)  # shorter than the password: every part cuts it
    shown, offset = "", 0
    while True:
        part = await engine.run("a", "read", {"offset": offset})
        shown += part.page.split("\n\n", 1)[1]
        if "next offset: " not in part.text:
            break
        offset = int(part.text.split("next offset: ")[1].rstrip("."))
    assert "[hidden]" in shown and "wörd" not in shown


async def test_screenshot_covers_secret_fields(engine, site, monkeypatch):
    await engine.run("a", "open", {"url": site + "/login"})
    page, seen = engine.tabs["a"].current, []
    shot = page.screenshot

    async def spy(**kw):
        seen.extend([await m.count() for m in kw["mask"]])
        return await shot(**kw)

    monkeypatch.setattr(page, "screenshot", spy)
    assert (await engine.run("a", "screenshot", {})).image.startswith(b"\x89PNG")
    assert seen == [2]  # the password and the code


async def test_no_picture_of_a_page_that_writes_the_password_out(engine, site):
    page = await engine.run("a", "open", {"url": site + "/login"})
    await engine.run(
        "a", "credential", {"ref": ref(page, '"Pass"'), "name": "k", "part": "password", "sites": ["127.0.0.1"]}
    )
    assert (await engine.run("a", "screenshot", {})).image  # only in its field, which is covered
    await engine.run("a", "click", {"ref": ref(page, "Show")})
    await refused(engine, "screenshot", "secret_shown")


async def test_a_call_cancelled_while_chrome_starts_leaves_it_usable(engine, site):
    await engine.run("a", "open", {"url": site})
    await close_window(engine)
    starting = asyncio.create_task(engine.run("a", "open", {"url": site}))
    await asyncio.sleep(0.05)
    starting.cancel()
    assert "Title: Home" in (await engine.run("a", "open", {"url": site})).page


async def test_real_chrome_as_the_owner_starts_it(engine, site):
    """Its sandbox and its own user agent, and none of Playwright's automation switches."""
    await engine.run("a", "open", {"url": site})
    page = engine.tabs["a"].current
    assert await page.evaluate("[navigator.webdriver, navigator.pdfViewerEnabled]") == [False, True]
    await page.goto("chrome://version")
    text = await page.evaluate("document.body.innerText")
    assert "--remote-debugging-pipe" in text  # the version page shows the switches Chrome was started with
    assert not any(s in text for s in ("--no-sandbox", "--user-agent", "--enable-automation", "--disable-extensions"))


async def test_closed_browser_starts_again_with_its_profile(engine, site):
    await engine.run("a", "open", {"url": site})
    await engine.tabs["a"].current.evaluate("document.cookie='kept=1; max-age=9999'")
    await close_window(engine)
    await refused(engine, "read", "no_tab")
    await engine.run("a", "open", {"url": site})
    assert "kept=1" in await engine.tabs["a"].current.evaluate("document.cookie")


async def test_owner_step_ends_when_the_page_moves_on(engine, site):
    await engine.run("a", "open", {"url": site})
    page = engine.tabs["a"].current
    waiting = asyncio.create_task(engine.run("a", "owner", {"minutes": 1}))
    await asyncio.sleep(1)
    assert not waiting.done()
    await page.goto(site + "/two")
    assert "Second page" in (await waiting).page
    await refused(engine, "owner", "timeout", minutes=0)


async def test_a_sent_code_is_typed_and_hidden(engine, site):
    code = {"name": "k", "part": "code", "value": "482915"}
    page = await engine.run("a", "open", {"url": site + "/login"})
    await refused(engine, "credential", "wrong_site", **code, ref=ref(page, '"Code"'), sites=["bank.example"])
    said = await engine.run("a", "credential", {**code, "ref": ref(page, '"Code"'), "sites": ["127.0.0.1"]})
    tab = engine.tabs["a"].current
    assert await tab.input_value("[name=code]") == "482915"
    assert "482915" not in said.text + (await engine.run("a", "read", {})).page
    # one box for each digit
    page = await engine.run("a", "open", {"url": site + "/boxes"})
    await engine.run("a", "credential", {**code, "ref": ref(page, "Digit0"), "sites": ["127.0.0.1"]})
    assert await tab.evaluate("[...document.querySelectorAll('input')].map(e => e.value).join('')") == "482915"
    lines = [ln for ln in (await engine.run("a", "read", {})).page.splitlines() if "Digit" in ln]
    assert len(lines) == 6 and all(ln.endswith("[hidden]") for ln in lines)


async def test_a_profile_from_before_gets_the_pdf_viewer_back(tmp_path):
    settings = tmp_path / "Preferences"
    settings.write_text('{"plugins": {"always_open_pdf_externally": true}, "x": 1}', encoding="utf-8")
    viewer(settings)
    assert settings.read_text(encoding="utf-8") == '{"plugins": {}, "x": 1}'
    viewer(tmp_path / "none")  # a new profile has none yet


async def test_the_pointer_moves_as_a_hand_moves_it():
    for start, end in (((10, 10), (900, 500)), ((400, 300), (401, 300.5)), ((50, 50), (50, 50))):
        points = curve(start, end)
        assert points[-1] == end and 1 <= len(points) <= 40
    path = curve((0, 0), (1000, 0))
    assert max(abs(y) for _, y in path) <= 250  # it bends, but not far
    steps = [math.dist(a, b) for a, b in itertools.pairwise(path)]
    assert steps[0] < max(steps) and steps[-1] < max(steps)  # slow at both ends


async def test_a_click_comes_after_the_pointer_moved_there(engine, site):
    page = await engine.run("a", "open", {"url": site + "/moves"})
    answer = await engine.run("a", "click", {"ref": ref(page, '"Here"')})
    moves = int(answer.page.split("Title: moves ")[1].split()[0])
    assert moves >= 8
