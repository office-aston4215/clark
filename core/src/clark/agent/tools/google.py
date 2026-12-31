"""Gmail and Calendar tools for the Google accounts in an Agent's `permissions.google_accounts` (D-AK).

Every call checks its `account` against the agent row; a refusal, a missing connection and a Google error all come
back as the tool's text. Mail and calendar text from Google is fenced (D-AG). No result, page or body caps (D-Z).
"""

import base64
import email.message
import email.utils
import json

import httpx

from clark.agent.tools.drive import DRIVE_TOOLS
from clark.common.text import fenced
from clark.connectors.google_schema import account_schema as _schema
from clark.kernel.google import GoogleError, NotConnected, allowed_accounts, mail_body, path_segment
from clark.kernel.google import api_for as _api_for
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3"
SCOPE_HINT = (
    "Google refused: the account was connected without this permission; the owner reconnects it "
    "on the Connections page."
)


def _headers(message: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in (message.get("payload") or {}).get("headers") or []}


def _split(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _message_url(message_id: str) -> str:
    return f"{GMAIL}/messages/{path_segment(message_id)}"


def _events_url(calendar: str, event_id: str = "") -> str:
    url = f"{CALENDAR}/calendars/{path_segment(calendar or 'primary')}/events"
    return f"{url}/{path_segment(event_id)}" if event_id else url


def _when(value: str) -> dict:
    """`yyyy-mm-dd` is an all-day date; anything else an RFC 3339 dateTime."""
    return {"date": value} if len(value) == 10 else {"dateTime": value}


async def _gmail_search(api, a: dict) -> str | ToolResult:
    lines = []
    async for page in api.pages(f"{GMAIL}/messages", {"q": a["query"], "maxResults": 500}):  # 500: the page maximum
        params = {"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]}
        for ref in page.get("messages") or []:  # in turn: Gmail refuses many concurrent requests per user (429)
            m = await api.call("GET", _message_url(ref["id"]), params=params)
            h = _headers(m)
            lines.append(
                f"id {m['id']} | thread {m.get('threadId', '')} | from {h.get('from', '')} | "
                f"subject {h.get('subject', '')} | date {h.get('date', '')} | {m.get('snippet', '')}"
            )
    return fenced("gmail", "\n".join(lines)) if lines else "No messages match."


async def _gmail_read(api, a: dict) -> str | ToolResult:
    return fenced("gmail", mail_body(await api.call("GET", _message_url(a["id"]), params={"format": "full"})))


def message_id(key: str, sender: str) -> str:
    return f"<clark.{key}@{sender.rpartition('@')[2]}>"


async def _sent_before(api, mid: str, a: dict) -> dict | None:
    """The mail an earlier run of this same send put in Sent, or None. Gmail replaces a client Message-ID and keeps
    the X-Clark-Effect header (the owner's check of 2026-12-12), so a send is found by `in:sent to: subject:` and that
    header; a matching Message-ID is accepted too."""
    to = email.utils.getaddresses([a["to"]])[0][1]
    subject = a["subject"].replace('"', " ")
    params = {"q": f'in:sent to:{to} subject:"{subject}"', "includeSpamTrash": "true"}
    async for page in api.pages(f"{GMAIL}/messages", params):
        for hit in page.get("messages") or []:
            meta = await api.call(
                "GET",
                _message_url(hit["id"]),
                params={"format": "metadata", "metadataHeaders": ["X-Clark-Effect", "Message-ID"]},
            )
            h = _headers(meta)
            if h.get("x-clark-effect") == a["_key"] or h.get("message-id") == mid:
                return hit
    return None


async def _gmail_send(api, a: dict) -> str | ToolResult:
    msg = email.message.EmailMessage()
    msg["From"] = api.email
    msg["To"] = a["to"]
    if a.get("cc"):
        msg["Cc"] = a["cc"]
    msg["Subject"] = a["subject"]
    body = {}
    if a.get("reply_to_id"):
        original = await api.call(
            "GET",
            _message_url(a["reply_to_id"]),
            params={"format": "metadata", "metadataHeaders": ["Message-ID", "References"]},
        )
        h = _headers(original)
        if h.get("message-id"):
            msg["In-Reply-To"] = h["message-id"]
            msg["References"] = " ".join(filter(None, [h.get("references"), h["message-id"]]))
        body["threadId"] = original["threadId"]
    msg.set_content(a["body"])
    if a.get("_key"):  # a repeat of this send is found in Sent instead of sent again
        mid = message_id(a["_key"], api.email)
        msg["Message-ID"] = mid
        msg["X-Clark-Effect"] = a["_key"]
        if hit := await _sent_before(api, mid, a):
            return (
                f"Already sent earlier: message {hit['id']} (thread {hit.get('threadId', '')}). A call with the "
                "same arguments ran earlier in this task; change one to send another."
            )
    body["raw"] = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    sent = await api.call("POST", f"{GMAIL}/messages/send", json=body)
    return f"Sent message {sent['id']} (thread {sent.get('threadId', body.get('threadId', ''))})."


async def _gmail_labels(api, a: dict) -> str | ToolResult:
    labels = (await api.call("GET", f"{GMAIL}/labels")).get("labels") or []
    by_key = {lab["id"]: lab["id"] for lab in labels} | {lab["name"].lower(): lab["id"] for lab in labels}
    add, remove = _split(a.get("add", "")), _split(a.get("remove", ""))
    unknown = [n for n in add + remove if n not in by_key and n.lower() not in by_key]
    if unknown:
        known = ", ".join(lab["name"] for lab in labels)
        return failure(f"Unknown labels: {', '.join(unknown)}. Labels: {known}", "not_found", effect_state="none")
    resolve = lambda names: [by_key.get(n) or by_key[n.lower()] for n in names]
    m = await api.call(
        "POST",
        _message_url(a["id"]) + "/modify",
        json={"addLabelIds": resolve(add), "removeLabelIds": resolve(remove)},
        idempotent=True,
    )
    return f"Message {a['id']} labels now: {', '.join(m.get('labelIds') or [])}"


async def _calendar_list(api, a: dict) -> str | ToolResult:
    params = {"singleEvents": "true", "orderBy": "startTime", "maxResults": 2500}  # 2500: the page maximum
    params |= {k: a[arg] for k, arg in (("timeMin", "time_min"), ("timeMax", "time_max"), ("q", "query")) if a.get(arg)}
    lines = []
    async for page in api.pages(_events_url(a.get("calendar", "")), params):
        for e in page.get("items") or []:
            start, end = (e.get(k) or {} for k in ("start", "end"))
            lines.append(
                f"id {e['id']} | {start.get('dateTime') or start.get('date', '')} - "
                f"{end.get('dateTime') or end.get('date', '')} | {e.get('summary', '')}"
                + (f" | at {e['location']}" if e.get("location") else "")
            )
    return fenced("calendar", "\n".join(lines)) if lines else "No events."


async def _calendar_create(api, a: dict) -> str | ToolResult:
    event = {"summary": a["summary"], "start": _when(a["start"]), "end": _when(a["end"])}
    event |= {k: a[k] for k in ("description", "location") if a.get(k)}
    if a.get("attendees"):
        event["attendees"] = [{"email": e} for e in _split(a["attendees"])]
    if a.get("_key"):  # D-BQ: the id derives from the effect key, so a repeat of this call is a 409
        event["id"] = base64.b32hexencode(bytes.fromhex(a["_key"])).decode().lower()[:32]
    try:
        made = await api.call("POST", _events_url(a["calendar"]), json=event, idempotent="id" in event)
    except GoogleError as e:
        if e.status != 409 or "id" not in event:
            raise
        # Calendar keeps the id of a deleted event too, so a deleted event also answers 409.
        try:
            old = await api.call("GET", _events_url(a["calendar"], event["id"]))
        except GoogleError:
            old = {}  # the event was made; only its link is missing
        if old.get("status") != "cancelled":
            return (
                f"Already created earlier: event {event['id']} {old.get('htmlLink', '')}".rstrip()
                + " (a call with the same arguments ran earlier in this session; change one to create another)"
            )
        del event["id"]  # deleted since: the owner gets a new one, under a fresh id
        made = await api.call("POST", _events_url(a["calendar"]), json=event)
    return f"Created event {made['id']} {made.get('htmlLink', '')}".rstrip()


async def _calendar_update(api, a: dict) -> str | ToolResult:
    try:
        fields = json.loads(a["fields"]) if isinstance(a["fields"], str) else a["fields"]
    except json.JSONDecodeError as e:
        return failure(f"fields is not valid JSON: {e}", "invalid_arguments", effect_state="none")
    if not isinstance(fields, dict):
        return failure("fields must be a JSON object.", "invalid_arguments", effect_state="none")
    await api.call("PATCH", _events_url(a["calendar"], a["event_id"]), json=fields)
    return f"Updated event {a['event_id']}."


async def _calendar_delete(api, a: dict) -> str | ToolResult:
    await api.call("DELETE", _events_url(a["calendar"], a["event_id"]))
    return f"Deleted event {a['event_id']}."


CALENDAR_ARG = "Calendar id; 'primary' is the account's own calendar."
TOOLS = [
    (
        "gmail_search",
        "Search mail with a Gmail query; every match: id, thread, from, subject, date, snippet.",
        _schema({"query": "Gmail search query, e.g. 'from:ann is:unread'."}),
        _gmail_search,
        False,
    ),
    (
        "gmail_read",
        "Read one mail: headers, attachment names and the whole text body.",
        _schema({"id": "Message id."}),
        _gmail_read,
        False,
    ),
    (
        "gmail_send",
        "Send a mail; with reply_to_id it replies in that message's thread.",
        _schema(
            {"to": "Recipients, comma-separated.", "subject": "Subject.", "body": "Plain-text body."},
            {"cc": "Cc recipients, comma-separated.", "reply_to_id": "Message id to reply to."},
        ),
        _gmail_send,
        True,
    ),
    (
        "gmail_labels",
        "Add or remove labels on a mail.",
        _schema(
            {"id": "Message id."},
            {
                "add": "Label names or ids to add, comma-separated.",
                "remove": "Label names or ids to remove, comma-separated.",
            },
        ),
        _gmail_labels,
        True,
    ),
    (
        "calendar_list",
        "List events (recurring ones expanded), ordered by start.",
        _schema(
            {},
            {
                "calendar": CALENDAR_ARG + " Default primary.",
                "time_min": "RFC 3339 lower bound of event end, e.g. 2026-12-10T00:00:00+09:00.",
                "time_max": "RFC 3339 upper bound of event start.",
                "query": "Free-text search.",
            },
        ),
        _calendar_list,
        False,
    ),
    (
        "calendar_create",
        "Create an event. start/end: RFC 3339 with offset, or yyyy-mm-dd for all-day.",
        _schema(
            {"calendar": CALENDAR_ARG, "summary": "Title.", "start": "Start.", "end": "End (exclusive)."},
            {"description": "Description.", "location": "Location.", "attendees": "Attendee emails, comma-separated."},
        ),
        _calendar_create,
        True,
    ),
    (
        "calendar_update",
        "Patch an event with the given fields of the Calendar event resource.",
        _schema(
            {
                "calendar": CALENDAR_ARG,
                "event_id": "Event id.",
                "fields": 'JSON object of event fields, e.g. {"summary": "New title"}.',
            }
        ),
        _calendar_update,
        True,
    ),
    (
        "calendar_delete",
        "Delete an event.",
        _schema({"calendar": CALENDAR_ARG, "event_id": "Event id."}),
        _calendar_delete,
        True,
    ),
]


def google_tools(agent_row: dict, api_for=_api_for, key=None) -> list[ToolSpec]:
    """`key(name, args)` is the ToolContext's effect key; handlers see it as `_key` in their args."""
    allowed = allowed_accounts(agent_row)

    def handler(name, fn, effect):
        async def run(a: dict) -> ToolResult:
            a = {**a, "_key": key(name, a) if key else None}  # the key covers the model's args only
            account = a.get("account", "")
            if account not in allowed:  # checked on every call, against this agent row
                return failure(
                    f"Account '{account}' is not in this agent's permissions.google_accounts ({', '.join(allowed)}).",
                    "account_denied",
                    effect_state="none",
                )
            try:
                result = await fn(api_for(account), a)
                if isinstance(result, ToolResult):
                    return result
                return ToolResult(result, effect_state="completed" if effect else "none")
            except NotConnected:
                return failure(
                    f"Google account {account} is not connected; the owner connects it on the Connections page.",
                    "not_connected",
                    effect_state="none",
                )
            except GoogleError as e:
                if e.reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"):
                    return failure(SCOPE_HINT, "insufficient_scope", effect_state="none")
                return failure(f"Google refused: {e.reason}", "google_error")
            except ValueError as e:  # a dot path segment, a header with a line break
                return failure(f"Invalid input: {e}", "invalid_arguments", effect_state="none")
            except httpx.HTTPError as e:  # e.g. 120 s of silence (D-AV): the model may call again
                return failure(f"Google did not answer ({type(e).__name__}); try again.", "transport", retryable=True)

        return run

    return [
        ToolSpec(name, desc, schema, handler(name, fn, effect), effect)
        for name, desc, schema, fn, effect in TOOLS + DRIVE_TOOLS
    ]
