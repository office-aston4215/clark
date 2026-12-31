"""An Agent's browser tools (D-GD), only with `permissions.browser` exactly true: Clark's own Chrome, run by the
`browser` process, and the reports on the Browser page of the Windows app. What a page says comes back fenced (D-AG).

A credential goes to `browser` by name; its value is read, typed and kept there, so it never enters this process, a tool
result, the ledger or a model. Only a sent code (`codes`) is found here and handed over. A screenshot is judged by the
Agent's own model chain, like `device_look`: tool results stay text. Files a page gets or gives stay inside
`permissions.paths` (any folder with a `bash` that waits for nobody, which reaches them all anyway)."""

import asyncio
import base64
import json
import string
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from clark.agent import device_loop
from clark.agent.codes import Codes
from clark.agent.context import ToolContext
from clark.agent.tools.device import SIGN_IN
from clark.agent.tools.schema import text_schema
from clark.browser import BROWSER_PORT
from clark.common import files
from clark.common.config import control_headers
from clark.common.credentials import CredentialError
from clark.common.runtime import DATA_ROOT
from clark.common.text import fenced
from clark.kernel import permissions
from clark.kernel.audit import audit
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.providers.base import ChainExhausted, Unsupported

REPORT_DIR = DATA_ROOT / "reports"
OWNER_MINUTES = 10
STEP_CHARS = 120
QUESTION = "Describe what the page shows, including what is visible only in the image."


class Unavailable(Exception):
    """The `browser` process does not answer."""


async def ask_browser(agent: str, op: str, args: dict) -> dict:
    """One operation to `browser` and its answer. Cancelled, the socket closes and the operation ends there."""
    try:
        async with connect(
            f"ws://127.0.0.1:{BROWSER_PORT}/browser",
            max_size=None,
            proxy=None,
            compression=None,
            additional_headers=control_headers(),
        ) as ws:
            await ws.send(json.dumps({"agent": agent, "op": op, "args": args}))
            return json.loads(await ws.recv())
    except (OSError, InvalidHandshake, TimeoutError) as e:
        raise Unavailable("The browser process is not running.") from e
    except ConnectionClosed as e:
        raise Unavailable("The browser process ended the call.") from e


async def _show_report(path: Path, by: str) -> str | None:
    from clark.device.overlay import show_report  # here: it loads the toast and audio code

    return await show_report(path, by)


def _roots(agent_row: dict) -> list[str]:
    if (agent_row.get("permissions") or {}).get("bash") is True and "bash" not in permissions.approval_required(
        agent_row
    ):
        return [f"{d}:\\" for d in string.ascii_uppercase]
    return permissions.allowed_paths(agent_row)


def _result(answer: dict, effect: bool) -> ToolResult:
    text = answer["text"] + (f"\n{fenced('web page', answer['page'])}" if answer.get("page") else "")
    if answer.get("code"):
        return failure(
            text,
            answer["code"],
            effect_state=answer["effect"] if effect else "none",
            retryable=answer["code"] == "timeout",
        )
    return ToolResult(text, effect_state="completed" if effect else "none")


def _bad(text: str, code: str = "invalid_arguments") -> ToolResult:
    return failure(text, code, effect_state="none")


class _Browser:
    """What one Agent's browser tools share: its row, the folders it may use and the sent codes it has typed."""

    def __init__(self, agent_row: dict, ctx: ToolContext, ask, show):
        self.agent_row, self.ctx, self.ask, self.show = agent_row, ctx, ask, show
        self.roots, self.codes = _roots(agent_row), Codes(ctx.db, agent_row)

    async def call(self, op: str, args: dict, effect: bool) -> ToolResult:
        try:
            return _result(await self.ask(self.agent_row["slug"], op, args), effect)
        except Unavailable as e:
            return failure(str(e), "browser_unavailable", retryable=True, effect_state="unknown" if effect else "none")

    async def open(self, a: dict) -> ToolResult:
        await audit(self.ctx.db, "browser.open", a["url"])
        return await self.call("open", a, False)

    async def upload(self, a: dict) -> ToolResult:
        try:
            paths = [str(files.inside(p, self.roots)) for p in a["paths"]]
        except files.PathRefused as e:
            return _bad(str(e), e.code)
        if missing := [p for p in paths if not Path(p).is_file()]:
            return _bad(f"No such file: {missing[0]}", "not_found")
        if not paths:
            return _bad("paths is empty.")
        return await self.call("upload", {"ref": a["ref"], "paths": paths}, True)

    async def download(self, a: dict) -> ToolResult:
        try:
            folder = str(files.inside(a["folder"], self.roots))
        except files.PathRefused as e:
            return _bad(str(e), e.code)
        return await self.call("download", {**a, "folder": folder}, True)

    async def screenshot(self, a: dict) -> ToolResult:
        path = None
        if a.get("path"):
            try:
                path = files.inside(a["path"], self.roots)
            except files.PathRefused as e:
                return _bad(str(e), e.code)
            if path.suffix.lower() != ".png" or path.exists():
                return _bad("path must be a new .png file.")
        try:
            answer = await self.ask(self.agent_row["slug"], "screenshot", {"full": bool(a.get("full"))})
        except Unavailable as e:
            return failure(str(e), "browser_unavailable", retryable=True, effect_state="none")
        if answer.get("code"):
            return _result(answer, False)
        image, said = base64.b64decode(answer["image"]), []
        if path is not None:
            try:
                await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
                await asyncio.to_thread(path.write_bytes, image)
            except OSError as e:
                return failure(f"The screenshot could not be saved: {e.strerror}.", "os_error")
            said.append(f"Saved to {path}.")
        if path is None or a.get("question"):
            try:
                seen = await device_loop.ask_image(
                    self.ctx.model_chain,
                    f"Question: {a.get('question') or QUESTION}\n\n{fenced('web page', answer['page'])}",
                    image,
                    self.ctx.meter(),
                )
                said.append(fenced("web page screenshot", seen))
            except (ChainExhausted, Unsupported) as e:
                said.append(f"No model could look at the screenshot: {e}. Use browser_read.")
                if path is None:
                    return failure(said[0], "model_failed", effect_state="none")
        return ToolResult("\n".join(said), effect_state="completed" if path else "none")

    async def credential(self, a: dict) -> ToolResult:
        name = a["credential"]
        rows = (
            await self.ctx.db.select("credentials", name=name)
            if name in permissions.allowed_credentials(self.agent_row)
            else []
        )
        if not rows:
            return _bad(f"Credential '{name}' is not permitted; the owner allows it under Permissions.", "denied")
        args = {"ref": a["ref"], "name": name, "part": a["part"], "sites": rows[0]["sites"]}
        if a["part"] == "code":
            try:
                args["value"] = await self.codes.take(a.get("from"))
            except CredentialError as e:
                return _bad(f"{e} Nothing was typed.", "no_code")
        await audit(self.ctx.db, "credential.use", name)  # the name only
        typed = await self.call("credential", args, True)
        if a["part"] == "code" and typed.effect_state != "none":
            self.codes.typed()
        return typed

    async def credentials(self, _: dict) -> ToolResult:
        rows = await self.ctx.db.select(
            "credentials", order="name", in_={"name": permissions.allowed_credentials(self.agent_row)}
        )
        return ToolResult(
            "\n".join(
                [
                    "Credentials you may use (names only; Clark types the values):",
                    *(
                        [
                            f"- {c['name']}: parts {', '.join(c['parts'])}; sites {', '.join(c['sites']) or 'none'}"
                            for c in rows
                        ]
                        or ["none"]
                    ),
                ]
            ),
            effect_state="none",
        )

    async def owner(self, a: dict) -> ToolResult:
        minutes = a.get("minutes", OWNER_MINUTES)
        return await self.call(
            "owner",
            {"until": a.get("until"), "step": " ".join((a.get("step") or "").split())[:STEP_CHARS], "minutes": minutes},
            False,
        )

    async def report(self, a: dict) -> ToolResult:
        if bool(a.get("path")) == bool(a.get("html")):
            return _bad("Give either path or html.")
        if a.get("html"):
            path = REPORT_DIR / f"{self.ctx.effect_key('report_show', a)[:16]}.html"
            await asyncio.to_thread(REPORT_DIR.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(path.write_text, a["html"], encoding="utf-8")
        else:
            try:
                named = a["path"]
                path = files.inside(
                    url2pathname(urlsplit(named).path) if named.lower().startswith("file:") else named, self.roots
                )
            except files.PathRefused as e:
                return _bad(str(e), e.code)
            if path.suffix.lower() not in (".html", ".htm", ".pdf") or not path.is_file():
                return _bad("path must be an existing .html, .htm or .pdf file.", "not_found")
        if problem := await self.show(path, self.agent_row.get("name") or self.agent_row["slug"]):
            return failure(
                f"The report was not shown: {problem} It is at {path}.",
                "not_shown",
                retryable=True,
                effect_state="none",
            )
        return ToolResult(f"The owner's Clark app shows it. File: {path}", effect_state="completed")


def _schema(required: dict[str, str], optional: dict[str, str] | None = None, **other: Any) -> dict:
    s = text_schema(required, optional)
    s["properties"] |= other
    return s


def _flag(d: str) -> dict:
    return {"type": "boolean", "description": d}


def _number(d: str, low: int = 0) -> dict:
    return {"type": "integer", "minimum": low, "description": d}


def browser_tools(agent_row: dict, ctx: ToolContext, ask=ask_browser, show=_show_report) -> list[ToolSpec]:
    if not permissions.browser_allowed(agent_row):
        return []
    browser = _Browser(agent_row, ctx, ask, show)

    def spec(name: str, description: str, args: dict, handler=None, effect: bool = True) -> ToolSpec:
        return ToolSpec(
            f"browser_{name}", description, args, handler or (lambda a: browser.call(name, a, effect)), effect
        )

    ref = "The element's ref from the last browser_read, such as e12."
    uploads = _schema(
        {"ref": "The file field or the button that opens the file dialog."},
        paths={"type": "array", "items": {"type": "string"}, "description": "Files to give the page."},
    )
    uploads["required"].append("paths")
    answers = _schema({}, {"text": "The answer to a prompt."}, accept=_flag("True: OK. False: Cancel."))
    answers["required"] = ["accept"]
    parts = _schema(
        {"ref": ref, "credential": "The credential's name."},
        {"from": "Only for code, when several came: a word of the service's name as its message shows it."},
        part={
            "type": "string",
            "enum": ["user", "password", "totp", "code"],
            "description": "Which part to type. `code`: the one-time code just sent by mail or message; every credential has it.",
        },
    )
    parts["required"].append("part")
    return [
        spec(
            "open",
            "Open a web page in Clark's own browser (real Chrome; its sign-ins last). It works in the background and never "
            "takes the owner's screen: prefer it to device_task for websites. Returns the page as an accessibility "
            "snapshot whose [ref=…] marks the other browser tools take.",
            _schema({"url": "http or https address."}, new_tab=_flag("Keep the current tab and open another.")),
            browser.open,
            effect=False,
        ),
        spec(
            "read",
            "Read the current tab: the accessibility snapshot with refs, or with `plain` the visible text only.",
            _schema(
                {},
                {"wait_for": "First wait until this text is on the page (up to 30 s)."},
                plain=_flag("The visible text instead of the snapshot."),
                offset=_number("Continue at the `next offset` of the last read."),
            ),
            effect=False,
        ),
        spec(
            "click",
            "Click an element; returns what changed on the page, or the whole page when it is short or another.",
            _schema({"ref": ref}, double=_flag("Double click.")),
        ),
        spec(
            "type",
            "Set a field's text, or choose a list's option by its label. Never type a password or code: "
            "browser_credential does.",
            _schema(
                {"ref": ref, "text": "The text; replaces what is there."},
                submit=_flag("Press Enter after it."),
                keys=_flag("Key by key, for a field that reacts to typing."),
            ),
        ),
        spec(
            "key",
            "Press a key in the current tab, such as Enter, Escape, Tab, ArrowDown or Control+A.",
            _schema({"key": "The key."}),
        ),
        spec(
            "scroll",
            "Scroll the current tab by a screen, or an element into view. The snapshot already holds what is off "
            "the screen: only for pages that load more as they scroll.",
            _schema(
                {}, {"ref": "Scroll to this element instead."}, direction={"type": "string", "enum": ["down", "up"]}
            ),
            effect=False,
        ),
        spec("upload", "Give files to a page's file field.", uploads, browser.upload),
        spec(
            "download",
            "Save a download the page started (browser_click says so) into a folder. Never replaces a file.",
            _schema({"folder": "The folder to save in."}, number=_number("Which download; default: the last.", 1)),
            browser.download,
        ),
        spec(
            "screenshot",
            "Look at the current tab: a vision model answers your question about its picture. With `path` the "
            "picture is saved. Fields that hold passwords and codes are covered.",
            _schema(
                {},
                {"question": "What to find out; default: describe the page.", "path": "Save as this new .png file."},
                full=_flag("The whole page, not only the visible part."),
            ),
            browser.screenshot,
            effect=False,
        ),
        spec(
            "tabs",
            "List your tabs and downloads, switch to a tab or close one.",
            _schema({}, select=_number("Switch to this tab.", 1), close=_number("Close this tab.", 1)),
            effect=False,
        ),
        spec("dialog", "Answer the page's open dialog (alert, confirm or prompt).", answers),
        spec(
            "credentials",
            "List the stored credentials you may use: names, parts and sites, never values.",
            _schema({}),
            browser.credentials,
            effect=False,
        ),
        spec(
            "credential",
            "Type a stored credential into a field. Give its name; you never see the value. It is typed only on "
            "the sites the owner set for it. Two-step sign-ins, in this order, by what the page offers (look for 'Try another "
            "way' too): part totp when the credential has it; a second password or PIN stored as its own credential; a code "
            "by mail, then by message: click what sends it once, then part code, which waits up to 60 s for it (for a code "
            "split over boxes, the first box; refused or expired: one new code, once); an approval in a phone app, with the "
            "page left open. Never add, change or remove a sign-in method. " + SIGN_IN,
            parts,
            browser.credential,
        ),
        spec(
            "owner",
            "For a step only the owner can do (a fingerprint, a passkey, a CAPTCHA, a payment password), when no other method is "
            "left (see browser_credential): shows them "
            "this tab in the Clark app and waits until the page moves on. First tell them what to do. Never do or guess such a "
            "step yourself.",
            _schema(
                {},
                {
                    "step": "What they must do, one short sentence such as 'Approve the sign-in on your phone.' It stands above the page.",
                    "until": "Wait until the address contains this; default: until the address changes.",
                },
                minutes=_number(f"How long to wait; default {OWNER_MINUTES}.", 1),
            ),
            browser.owner,
            effect=False,
        ),
        ToolSpec(
            "report_show",
            "Show the owner a report on the Browser page of the Clark app on the Main Computer: an HTML or "
            "PDF file (`path`; a PDF opens in the browser's PDF viewer, so give its path itself, not an HTML page "
            "wrapping it), or `html` that Clark stores and shows. Maps, fonts and scripts from the web load.",
            _schema(
                {},
                {
                    "path": "An .html or .pdf file on the Main Computer (a file:/// address works too).",
                    "html": "The whole HTML document.",
                },
            ),
            browser.report,
            effect=True,
        ),
    ]
