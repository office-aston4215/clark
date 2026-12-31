"""An Agent's web tools (D-DW): `web_search` (Gemini grounding with Google Search) and `web_fetch` (a public page's
main text, paged). Both only with `permissions.web` exactly true; both results are fenced (D-AG); every call writes an
audit row. `google.genai` and `trafilatura` are imported inside functions: an Agent's start imports no provider SDK."""

import asyncio
import re
import secrets
import time
from collections import OrderedDict

import httpx

from clark.agent.context import ToolContext
from clark.agent.tools.schema import text_schema
from clark.common.files import FILE_READ_PAGE, page_offset
from clark.common.text import fenced
from clark.connectors.web_guard import UrlRefused, guarded_client
from clark.documents import parse
from clark.documents.parse import INGEST_DIR
from clark.kernel import permissions
from clark.kernel.audit import audit
from clark.kernel.keys import KeyStore, NoKey, with_key
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

FETCH_TIMEOUT = httpx.Timeout(10.0)  # connect, read and write each
FETCH_TOTAL_SECONDS = 30
MAX_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
SHORT_TEXT = 200
CACHE_SECONDS, CACHE_SIZE = 600, 32
JS_NOTE = (
    "The page gave little or no text: it may be drawn by JavaScript. browser_open shows such a "
    "page (permissions.browser), or Device Use."
)
HTML = ("text/html", "application/xhtml+xml")
CACHE: OrderedDict[str, tuple[float, str, str, str]] = OrderedDict()  # url -> (time, final url, title, text)


def CLIENT_FACTORY() -> httpx.AsyncClient:  # a module hook the tests replace
    return guarded_client(timeout=FETCH_TIMEOUT, max_redirects=MAX_REDIRECTS)


class _Refusal(Exception):
    def __init__(self, text: str, code: str, status: int | None = None):
        super().__init__(text)
        self.text, self.code, self.status = text, code, status


def _check_url(url: str) -> None:
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        raise _Refusal("Not a valid URL.", "invalid_arguments") from None
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise _Refusal("Only http and https URLs are fetched.", "invalid_arguments")
    if parsed.userinfo:
        raise _Refusal("A URL with a user name or password is not fetched.", "invalid_arguments")


async def _download(url: str) -> tuple[str, str, bytes, int]:
    """(final url, media type, body, status). Raises _Refusal. Redirects are followed here, not by httpx: httpx reads
    each redirect body whole, past the size cap; here a redirect body is closed unread and every hop is checked."""
    async with CLIENT_FACTORY() as client:
        for _ in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", url, follow_redirects=False) as response:
                if response.next_request is None:
                    return await _read(response)
                url = str(response.next_request.url)
            _check_url(url)
        raise _Refusal(f"More than {MAX_REDIRECTS} redirects.", "http_status")


async def _read(response: httpx.Response) -> tuple[str, str, bytes, int]:
    if response.status_code >= 400 or response.is_redirect:  # a 3xx here has no usable Location
        raise _Refusal(f"The site answered HTTP {response.status_code}.", "http_status", response.status_code)
    declared = response.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > MAX_BYTES:  # a malformed value counts as unknown
        raise _Refusal(f"The page is larger than {MAX_BYTES // 2**20} MB.", "too_large", response.status_code)
    chunks, size = [], 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_BYTES:
            raise _Refusal(f"The page is larger than {MAX_BYTES // 2**20} MB.", "too_large", response.status_code)
        chunks.append(chunk)
    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime):  # the site's own text never reaches the model unfenced
        mime = ""
    return str(response.url), mime, b"".join(chunks), response.status_code


def _html_text(body: bytes, url: str) -> tuple[str, str]:
    import trafilatura

    text = (
        trafilatura.extract(
            body,
            url=url,
            output_format="markdown",
            with_metadata=True,
            include_links=True,
            include_tables=True,
            include_comments=False,
        )
        or ""
    )
    title = ""
    if text.startswith("---\n"):  # trafilatura's metadata block
        head, _, rest = text[4:].partition("\n---\n")
        title = next((line[7:].strip() for line in head.splitlines() if line.startswith("title: ")), "")
        text = rest.strip()
    return title, text


async def _document_text(body: bytes, suffix: str) -> str:
    INGEST_DIR.mkdir(parents=True, exist_ok=True)
    path = INGEST_DIR / f"web-{secrets.token_hex(8)}{suffix}"
    try:
        path.write_bytes(body)
        return await parse.parse_text(path)
    finally:
        path.unlink(missing_ok=True)


async def _extract(url: str, mime: str, body: bytes) -> tuple[str, str]:
    if mime in HTML:
        return await asyncio.to_thread(_html_text, body, url)
    if suffix := parse.MIME_FORMATS.get(mime):
        try:
            return "", await _document_text(body, suffix)
        except parse.ParseError as e:
            raise _Refusal(f"The document could not be read: {e.reason}", "unsupported_type") from None
    if mime.startswith("text/") or mime == "application/json" or mime.endswith(("+json", "+xml")):
        return "", body.decode("utf-8", "replace")
    raise _Refusal(f"No text extraction for {mime or 'an unnamed type'}.", "unsupported_type")


async def _page_source(url: str) -> tuple[str, str, str, int, int]:
    """(final url, title, text, status, bytes) from the cache or the web."""
    now = time.monotonic()
    if (hit := CACHE.get(url)) and now - hit[0] < CACHE_SECONDS:
        CACHE.move_to_end(url)
        return hit[1], hit[2], hit[3], 200, 0
    async with asyncio.timeout(FETCH_TOTAL_SECONDS):  # a trafilatura thread runs on, but the tool answers in time
        final, mime, body, status = await _download(url)
        title, text = await _extract(final, mime, body)
    CACHE[url] = (now, final, title, text)
    CACHE.move_to_end(url)
    while len(CACHE) > CACHE_SIZE:
        CACHE.popitem(last=False)
    return final, title, text, status, len(body)


def _page(final: str, title: str, text: str, offset: int) -> str:
    page = text[offset : offset + FILE_READ_PAGE]
    more = offset + len(page) < len(text)
    note = f"next offset: {offset + len(page)}" if more else "end of page"
    if len(text.strip()) < SHORT_TEXT:
        note += "\n" + JS_NOTE
    return fenced("web_page", f"URL: {final}\nTitle: {title}\n\n{page}") + f"\n{note}"


SEARCH_SECONDS = 15


def _key_refused(e: Exception) -> bool:
    """Gemini refused the key itself (HTTP 401 or API_KEY_INVALID), not the request or the quota."""
    from google.genai import errors

    from clark.providers.gemini import limit_error

    return isinstance(e, errors.APIError) and bool((limit := limit_error(e)) and limit.broken)


async def SEARCH_CALL(query: str, model: str, key: str):  # a module hook the tests replace
    """One grounded generate_content call with Google Search as the only tool."""
    from google import genai
    from google.genai import types

    # attempts=1: one try, no library retry
    client = genai.Client(api_key=key, http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)))
    try:
        return await client.aio.models.generate_content(
            model=model,
            contents=query,
            config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
        )
    finally:
        await client.aio.aclose()


def format_search(response) -> tuple[str, int]:
    """(answer with numbered sources and the queries run, number of sources)."""
    candidate = (getattr(response, "candidates", None) or [None])[0]
    meta = getattr(candidate, "grounding_metadata", None)
    sources = [
        c.web
        for c in (getattr(meta, "grounding_chunks", None) or [])
        if getattr(c, "web", None) and getattr(c.web, "uri", None)
    ]
    lines = [(getattr(response, "text", None) or "").strip()]
    if sources:
        lines += ["", "Sources:"] + [
            f"{i}. {s.title or ''} {s.uri}".replace("  ", " ") for i, s in enumerate(sources, 1)
        ]
    if queries := getattr(meta, "web_search_queries", None) or []:
        lines += ["", "Searched: " + "; ".join(queries)]
    return "\n".join(lines).strip(), len(sources)


def web_tools(agent_row: dict, ctx: ToolContext) -> list[ToolSpec]:
    if not permissions.web_allowed(agent_row):
        return []

    async def fetch(a: dict) -> ToolResult:
        url = a.get("url")
        if not isinstance(url, str):
            return failure("Missing argument 'url'.", "invalid_arguments", effect_state="none")
        try:
            offset = page_offset(a)
            if offset < 0:
                raise ValueError("offset cannot be negative")
        except ValueError as e:
            return failure(str(e), "invalid_arguments", effect_state="none")
        status, size, code, reason = None, 0, None, None
        try:
            _check_url(url)
            final, title, text, status, size = await _page_source(url)
            if not text.strip():
                raise _Refusal("No text could be extracted from the page. " + JS_NOTE, "empty_page", status)
            return ToolResult(_page(final, title, text, offset), effect_state="none")
        except _Refusal as e:
            code, status = e.code, e.status or status
            return failure(e.text, code, effect_state="none")
        except UrlRefused as e:
            code, reason = "url_refused", str(e)  # the resolved address goes to the audit row, not the model
            return failure(
                "That host is not a public web address; Clark does not fetch from it.", code, effect_state="none"
            )
        except (TimeoutError, httpx.TimeoutException):
            code = "timeout"
            return failure(f"The page did not answer within {FETCH_TOTAL_SECONDS} s.", code, effect_state="none")
        except httpx.HTTPError as e:
            code = "network_error"
            return failure(f"The page could not be reached ({type(e).__name__}).", code, effect_state="none")
        except Exception as e:  # noqa: BLE001 - hostile pages and temp-file errors must not escape the tool
            code = "unsupported_type"
            return failure(f"The page could not be read ({type(e).__name__}).", code, effect_state="none")
        finally:
            if code != "invalid_arguments":
                details = {"status": status, "bytes": size, "code": code}
                if reason:
                    details["reason"] = reason
                await audit(ctx.db, "web.fetch", url, details)

    async def search(a: dict) -> ToolResult:
        query = a.get("query")
        if not isinstance(query, str) or not query.strip():
            return failure("Missing argument 'query'.", "invalid_arguments", effect_state="none")
        sources, code = 0, None
        try:
            model = await ctx.db.setting("web.search_model")
            store = KeyStore(ctx.db)

            async def ask(key, value):
                return key.id, await SEARCH_CALL(query, model, value)

            async with asyncio.timeout(SEARCH_SECONDS):
                key_id, response = await with_key(store, "google", ask, _key_refused)
            if meta := getattr(
                response, "usage_metadata", None
            ):  # counted outside the timeout: a slow write costs no answer
                from clark.providers.gemini import used

                # its tokens; Google's fee per search is not in them
                await store.spent(key_id, "google", model, used(meta))
            text, sources = format_search(response)
            if not text:
                code = "search_unavailable"
                return failure("Gemini gave no answer for this query.", code, effect_state="none")
            return ToolResult(fenced("web_search", text), effect_state="none")
        except NoKey:
            code = "search_unavailable"
            return failure(
                "No usable Google key. Add one on Settings → Accounts and keys in the Clark app.",
                code,
                effect_state="none",
            )
        except TimeoutError:
            code = "timeout"
            return failure(f"The search did not answer within {SEARCH_SECONDS} s.", code, effect_state="none")
        except Exception as e:  # noqa: BLE001 - google.genai errors and transport errors; the SDK is not imported here
            code = "search_unavailable"
            status = getattr(e, "code", None)
            why = "the free quota is spent (429)" if status == 429 else f"Gemini refused ({status or type(e).__name__})"
            return failure(f"The search is unavailable: {why}.", code, effect_state="none")
        finally:
            await audit(ctx.db, "web.search", query, {"sources": sources, "code": code})

    return [
        ToolSpec(
            "web_search",
            "Search the web with Google; returns a short answer, numbered sources and the queries "
            "run. Sources may be checked with web_fetch.",
            text_schema({"query": "What to find."}),
            search,
            effect=False,
        ),
        ToolSpec(
            "web_fetch",
            f"Read a public web page or document (HTML, PDF, Office, HWPX, text) as text, "
            f"{FILE_READ_PAGE} characters from `offset`; the result gives the next offset.",
            text_schema({"url": "http or https URL."}, {"offset": "Character offset (default 0)."}),
            fetch,
            effect=False,
        ),
    ]
