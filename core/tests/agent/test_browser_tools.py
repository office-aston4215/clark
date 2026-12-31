"""The browser tools with a stand-in for the `browser` process and for the app's report window."""

import base64

import pytest

from clark.agent.tools import browser as bt
from clark.providers.base import Unsupported


class Db:
    async def select(self, table, **kw):
        assert table == "credentials"
        rows = [{"name": "k", "parts": ["user", "password"], "sites": ["a.example"]}]
        return [r for r in rows if r["name"] == kw.get("name", "k")]


class Ctx:
    db, model_chain = Db(), None

    def meter(self):
        return None

    def effect_key(self, name, args):
        return "f" * 64


@pytest.fixture(autouse=True)
def audits(monkeypatch, tmp_path):
    rows = []

    async def fake(db, action, target=None, details=None, **kw):
        rows.append((action, target, details))

    monkeypatch.setattr(bt, "audit", fake)
    monkeypatch.setattr(bt, "REPORT_DIR", tmp_path / "reports")
    return rows


def tools(perms, answer=None):
    asked, shown = [], []

    async def ask(agent, op, args):
        asked.append((agent, op, args))
        if isinstance(answer, Exception):
            raise answer
        return {"text": "Done.", "page": "PAGE", "code": None, "effect": "completed"} | (answer or {})

    async def show(path, by):
        shown.append(path)
        assert by == "Mail"

    made = bt.browser_tools({"slug": "a", "name": "Mail", "permissions": perms}, Ctx(), ask, show)
    return {t.name: t for t in made}, asked, shown


def test_only_with_the_permission():
    assert tools({})[0] == {} and tools({"browser": "true"})[0] == {}
    made = tools({"browser": True})[0]
    assert {
        "browser_open",
        "browser_read",
        "browser_click",
        "browser_type",
        "browser_scroll",
        "browser_upload",
        "browser_download",
        "browser_screenshot",
        "browser_tabs",
        "browser_credential",
        "browser_owner",
        "report_show",
    } <= set(made)


async def test_what_a_page_says_is_fenced():
    made, asked, _ = tools({"browser": True})
    r = await made["browser_open"].handler({"url": "https://a.example/"})
    assert "data from outside Clark (web page)" in r.text and asked == [("a", "open", {"url": "https://a.example/"})]
    made, *_ = tools({"browser": True}, {"code": "timeout", "effect": "unknown"})
    r = await made["browser_click"].handler({"ref": "e1"})
    assert not r.ok and r.effect_state == "unknown" and "data from outside Clark" in r.text
    made, *_ = tools({"browser": True}, bt.Unavailable("The browser process is not running."))
    assert (await made["browser_read"].handler({})).code == "browser_unavailable"


async def test_credentials_go_by_name_to_their_sites(audits):
    made, asked, _ = tools({"browser": True, "credentials": ["k"]})
    assert "k: parts user, password; sites a.example" in (await made["browser_credentials"].handler({})).text
    assert (await made["browser_credential"].handler({"ref": "e1", "credential": "k", "part": "password"})).ok
    assert asked == [("a", "credential", {"ref": "e1", "name": "k", "part": "password", "sites": ["a.example"]})]
    assert audits == [("credential.use", "k", None)]
    made, asked, _ = tools({"browser": True})
    assert (
        await made["browser_credential"].handler({"ref": "e1", "credential": "k", "part": "password"})
    ).code == "denied"
    assert asked == []


async def test_files_stay_in_the_permitted_folders(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "in/x.txt").touch()
    (tmp_path / "out.txt").touch()
    made, asked, _ = tools({"browser": True, "paths": [str(tmp_path / "in")]})
    assert (
        await made["browser_upload"].handler({"ref": "e1", "paths": [str(tmp_path / "out.txt")]})
    ).code == "path_refused"
    assert (await made["browser_download"].handler({"folder": str(tmp_path)})).code == "path_refused"
    assert (await made["browser_screenshot"].handler({"path": str(tmp_path / "x.png")})).code == "path_refused"
    assert asked == []
    assert (await made["browser_upload"].handler({"ref": "e1", "paths": [str(tmp_path / "in/x.txt")]})).ok
    made, *_ = tools({"browser": True, "bash": True})
    assert (await made["browser_download"].handler({"folder": str(tmp_path)})).ok


async def test_a_shell_that_waits_for_the_owner_opens_no_other_folder(tmp_path):
    (tmp_path / "in").mkdir()
    for f in ("in/x.txt", "out.txt"):
        (tmp_path / f).touch()
    made, asked, _ = tools({"browser": True, "bash": True, "approval": ["bash"], "paths": [str(tmp_path / "in")]})
    assert (
        await made["browser_upload"].handler({"ref": "e1", "paths": [str(tmp_path / "out.txt")]})
    ).code == "path_refused"
    assert asked == []
    assert (await made["browser_upload"].handler({"ref": "e1", "paths": [str(tmp_path / "in/x.txt")]})).ok


async def test_screenshot_is_judged_by_the_agents_model(monkeypatch, tmp_path):
    seen = []

    async def ask_image(chain, text, image, events):
        seen.append((text, image))
        if "blind" in text:
            raise Unsupported("no images")
        return "a map"

    monkeypatch.setattr(bt.device_loop, "ask_image", ask_image)
    made, *_ = tools({"browser": True, "paths": [str(tmp_path)]}, {"image": base64.b64encode(b"png").decode()})
    shot = made["browser_screenshot"].handler
    r = await shot({"question": "What is it?"})
    assert (
        "a map" in r.text
        and "data from outside Clark" in r.text
        and "What is it?" in seen[0][0]
        and seen[0][1] == b"png"
    )
    assert (
        (await shot({"path": str(tmp_path / "s.png")})).ok
        and (tmp_path / "s.png").read_bytes() == b"png"
        and len(seen) == 1
    )
    assert not (await shot({"path": str(tmp_path / "s.png")})).ok  # never replaced
    assert (await shot({"question": "blind"})).code == "model_failed"


async def test_report_is_shown_from_a_file_an_address_or_html(tmp_path):
    page = tmp_path / "보고 서.html"
    page.write_text("<h1>x</h1>", encoding="utf-8")
    made, _, shown = tools({"browser": True, "paths": [str(tmp_path)]})
    report = made["report_show"].handler
    assert (await report({"path": str(page)})).ok and (await report({"path": page.as_uri()})).ok
    assert shown == [page, page]
    assert (await report({"html": "<h1>안녕</h1>"})).ok and shown[2].read_text(encoding="utf-8") == "<h1>안녕</h1>"
    pdf = tmp_path / "보고.PDF"
    pdf.write_bytes(b"%PDF-1.4")
    assert (
        (await report({"path": str(pdf)})).ok and (await report({"path": pdf.as_uri()})).ok and shown[3:] == [pdf, pdf]
    )
    assert (await report({"path": str(tmp_path / "none.pdf")})).code == "not_found"
    assert (await report({"path": "C:/Windows/win.ini"})).code == "path_refused"
    (tmp_path / "x.txt").touch()
    assert (await report({"path": str(tmp_path / "x.txt")})).code == "not_found"
    assert (await report({})).code == "invalid_arguments"


async def test_a_sent_code_goes_to_the_page_and_not_into_the_answer(monkeypatch, audits):
    used, problem = [], []

    async def take(self, sender=None):
        if problem:
            raise bt.CredentialError(problem[0])
        return "482915"

    monkeypatch.setattr(bt.Codes, "take", take)
    monkeypatch.setattr(bt.Codes, "typed", lambda self: used.append(1))
    perms, args = {"browser": True, "credentials": ["k"]}, {"ref": "e1", "credential": "k", "part": "code", "from": "K"}
    made, asked, _ = tools(perms)
    r = await made["browser_credential"].handler(args)
    assert r.ok and "482915" not in r.text and used == [1] and "482915" not in str(audits)
    assert asked == [
        ("a", "credential", {"ref": "e1", "name": "k", "part": "code", "sites": ["a.example"], "value": "482915"})
    ]
    made, *_ = tools(perms, {"code": "wrong_site", "effect": "none"})
    assert not (await made["browser_credential"].handler(args)).ok and used == [1]  # still unused
    problem.append("No new code came.")
    made, asked, _ = tools(perms)
    assert (await made["browser_credential"].handler(args)).code == "no_code" and asked == []
