import asyncio
import base64
import contextlib
import json
import threading
import time
import uuid
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from google.cloud.pubsub_v1.types import FlowControl
from keyring.errors import KeyringError, PasswordDeleteError

from clark.kernel import google
from clark.kernel.google import mail_body
from clark.trigger import events, gmail, store

EMAIL = f"t-{uuid.uuid4().hex[:8]}@example.com"
CLIENT = json.dumps({"client_id": "cid", "client_secret": "csecret"})
db_test = pytest.mark.db


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


def message(mid: str, labels: list[str], text: str = "hello", ms: int = 0, html: bool = False) -> dict:
    mime = "text/html" if html else "text/plain"
    return {
        "id": mid,
        "threadId": f"th-{mid}",
        "labelIds": labels,
        "internalDate": str(ms),
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "Ann <ann@example.com>"},
                {"name": "To", "value": EMAIL},
                {"name": "Subject", "value": f"Subject {mid}"},
                {"name": "Date", "value": "Wed, 9 Dec 2026"},
            ],
            "parts": [
                {
                    "mimeType": mime,
                    "headers": [{"name": "Content-Type", "value": f"{mime}; charset=UTF-8"}],
                    "body": {"data": b64(text)},
                },
                {"mimeType": "application/pdf", "filename": "report.pdf", "body": {"attachmentId": "a1"}},
            ],
        },
    }


class Gmail:
    """A fake Gmail mailbox behind httpx.MockTransport; it counts the calls."""

    def __init__(self):
        self.history_id = 100
        self.history: list[dict] = []
        self.messages: dict[str, dict] = {}
        self.calls: list[str] = []
        self.gone = False  # history.list answers 404
        self.token_error = None
        self.watches: list[dict] = []
        self.stop_refused = False  # /stop answers 429
        self.vault: dict[str, str] = {}  # the fake keyring

    def add(self, mid: str, labels: list[str], **kw) -> None:
        self.history_id += 1
        self.messages[mid] = message(mid, labels, ms=int(time.time() * 1000) + self.history_id, **kw)
        ref = {"id": mid, "threadId": f"th-{mid}", "labelIds": labels}
        self.history.append({"id": str(self.history_id), "messagesAdded": [{"message": ref}]})

    def label(self, mid: str, label: str) -> None:
        self.history_id += 1
        self.messages[mid]["labelIds"].append(label)
        ref = {"id": mid, "threadId": f"th-{mid}", "labelIds": self.messages[mid]["labelIds"]}
        self.history.append({"id": str(self.history_id), "labelsAdded": [{"message": ref, "labelIds": [label]}]})

    def handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/gmail/v1/users/me")
        q = parse_qs(req.url.query.decode())
        if req.url.path == "/token":
            if self.token_error:
                return httpx.Response(400, json={"error": self.token_error})
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        self.calls.append(f"{req.method} {path}")
        if path == "/profile":
            return httpx.Response(200, json={"emailAddress": EMAIL, "historyId": str(self.history_id)})
        if path == "/watch":
            self.watches.append(json.loads(req.content))
        if path == "/stop" and self.stop_refused:
            return httpx.Response(429, json={"error": {"code": 429}})
        if path in ("/watch", "/stop"):
            return httpx.Response(200, json={"historyId": str(self.history_id), "expiration": "1"})
        if path == "/history":
            if self.gone:
                return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND"}})
            assert q["historyTypes"] == ["messageAdded", "labelAdded"]
            records = [h for h in self.history if int(h["id"]) > int(q["startHistoryId"][0])]
            return self.page(records, q, "history", {"historyId": str(self.history_id)})
        if path == "/messages":
            query = q["q"][0]
            # newer_than:30d
            floor = (
                int(query.removeprefix("after:")) * 1000 + 999
                if query.startswith("after:")
                else int(time.time() * 1000) - 30 * 86_400_000
            )
            found = [
                {"id": m["id"]}
                for m in reversed(self.messages.values())
                if q["labelIds"][0] in m["labelIds"] and int(m["internalDate"]) > floor
            ]
            return self.page(found, q, "messages", {})
        mid = path.removeprefix("/messages/")
        assert q["format"] == ["full"]
        return httpx.Response(200, json=self.messages[mid])

    @staticmethod
    def page(items, q, key, extra) -> httpx.Response:
        """Two items per page, so paging is exercised."""
        at = int(q.get("pageToken", ["0"])[0])
        body = {key: items[at : at + 2], **extra}
        if at + 2 < len(items):
            body["nextPageToken"] = str(at + 2)
        return httpx.Response(200, json=body)


@pytest.fixture
def mailbox(monkeypatch):
    def delete(s, n):
        if n not in vault:
            raise PasswordDeleteError("absent")
        del vault[n]

    vault = {"google.oauth_client": CLIENT, f"google:{EMAIL}": json.dumps({"refresh_token": "rt"})}
    monkeypatch.setattr(google.keyring, "get_password", lambda s, n: vault.get(n))
    monkeypatch.setattr(google.keyring, "set_password", lambda s, n, v: vault.__setitem__(n, v))
    monkeypatch.setattr(google.keyring, "delete_password", delete)
    box = Gmail()
    box.vault = vault
    box.api_for = lambda email: google.GoogleApi(email, httpx.MockTransport(box.handle))
    return box


@pytest.fixture
async def agent(db):
    tag = uuid.uuid4().hex[:8]
    row = await db.insert(
        "agents", {"slug": f"t-gm-{tag}", "name": "g", "enabled": False, "permissions": {"google_accounts": [EMAIL]}}
    )
    yield row
    await db.delete("agents", id=row["id"])  # cascades to its triggers, events and messages


async def keep(db, api_for, **where) -> None:
    """One keep_watches pass, then its per-account tasks."""
    await gmail.keep_watches(db, api_for, **where)
    await asyncio.gather(*gmail._keeping.values())


async def trigger(db, agent, box, label="INBOX") -> dict:
    row = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "gmail", "spec": {"account": EMAIL, "label": label}}
    )
    await keep(db, box.api_for, agent_id=agent["id"])
    return row


async def mail_events(db, row) -> list[str]:
    return sorted(e["payload"]["message_id"] for e in await db.select("events", trigger_id=row["id"]))


class Note:
    """A Pub/Sub message as the callback gets it."""

    def __init__(self, data: dict):
        self.data = json.dumps(data).encode()
        self.acked = self.nacked = 0

    def ack(self):
        self.acked += 1

    def nack(self):
        self.nacked += 1


async def notify(db, box, agent) -> Note:
    note = Note({"emailAddress": EMAIL, "historyId": box.history_id})
    await asyncio.to_thread(gmail._callback(db, asyncio.get_running_loop(), box.api_for, agent_id=agent["id"]), note)
    await asyncio.wait_for(asyncio.gather(*gmail._reads.tasks.values()), 30)  # the read the callback handed off
    return note


@db_test
async def test_new_inbox_mail_becomes_one_event(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX", "UNREAD"])
    first, second = await notify(db, mailbox, agent), await notify(db, mailbox, agent)
    assert (first.acked, second.acked, first.nacked + second.nacked) == (1, 1, 0)
    (event,) = await db.select("events", trigger_id=row["id"])
    assert event["body"].startswith("New mail from Ann <ann@example.com>: Subject m1\n")
    assert event["dedup_key"] == f"gmail:{row['id']}:m1"
    (row,) = await db.select("triggers", id=row["id"])
    assert row["cursor"]["history_id"] == str(mailbox.history_id)
    assert row["cursor"]["last_message_ms"] == int(mailbox.messages["m1"]["internalDate"])


@db_test
async def test_label_added_later_is_delivered(db, agent, mailbox):
    row = await trigger(db, agent, mailbox, label="Label_7")
    mailbox.add("m1", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == []
    mailbox.label("m1", "Label_7")
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["m1"]


@db_test
async def test_mail_of_other_label_ignored(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["Label_9"])
    mailbox.label("m1", "STARRED")
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == []
    assert not any(c.startswith("GET /messages/") for c in mailbox.calls)


@db_test
async def test_history_404_catches_up_by_search(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    (row,) = await db.select("triggers", id=row["id"])
    await db.update("triggers", {"cursor": {**row["cursor"], "last_message_ms": 0}}, id=row["id"])
    for n in range(3):
        mailbox.add(f"m{n}", ["INBOX"])
    mailbox.add("x", ["SENT"])
    mailbox.gone = True
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["m0", "m1", "m2"]
    (row,) = await db.select("triggers", id=row["id"])
    assert row["cursor"]["history_id"] == str(mailbox.history_id)
    assert row["cursor"]["last_message_ms"] == int(mailbox.messages["m2"]["internalDate"])


def test_html_only_mail_body_as_text():
    m = message("m1", ["INBOX"], "<html><style>p{}</style><p>Hello <b>there</b></p><div>bye</div></html>", html=True)
    body = mail_body(m)
    assert body.startswith("New mail from Ann <ann@example.com>: Subject m1\nFrom: Ann <ann@example.com>\n")
    assert "Attachments: report.pdf\n\n" in body
    assert body.endswith("\n\nHello there\nbye")
    assert "<" not in body.split("\n\n", 1)[1] and "p{}" not in body


@db_test
async def test_long_mail_not_truncated(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    text = "0123456789abcdef" * (200 * 1024 // 16)
    mailbox.add("m1", ["INBOX"], text=text)
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    (event,) = await db.select("events", trigger_id=row["id"])
    assert event["body"].endswith("\n\n" + text)


async def errors(db, agent) -> list[dict]:
    core = await db.core()
    return await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")


@db_test
async def test_failed_insert_acked_and_next_read_delivers(db, agent, mailbox, monkeypatch):
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX"])

    async def broken(*args, **kwargs):
        raise RuntimeError("insert failed")

    monkeypatch.setattr(db, "insert_new", broken)
    note = await notify(db, mailbox, agent)
    assert (note.acked, note.nacked) == (1, 0)  # a nack would only bring it straight back
    (error,) = await errors(db, agent)
    assert gmail.READ_PROBLEM in error["body"] and "RuntimeError" in error["body"]
    monkeypatch.delattr(db, "insert_new")  # the instance attribute goes; Db.insert_new is back
    assert await mail_events(db, row) == []
    await notify(db, mailbox, agent)  # the cursor had not moved
    assert await mail_events(db, row) == ["m1"]
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


@db_test
async def test_invalid_grant_on_notification_reported_once_and_acked(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX"])
    mailbox.token_error = "invalid_grant"
    notes = [await notify(db, mailbox, agent), await notify(db, mailbox, agent)]
    assert [(n.acked, n.nacked) for n in notes] == [(1, 0), (1, 0)]
    (error,) = await errors(db, agent)
    assert gmail.READ_PROBLEM in error["body"] and "invalid_grant" in error["body"]
    mailbox.token_error = None
    await notify(db, mailbox, agent)
    assert await mail_events(db, row) == ["m1"]
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


@db_test
async def test_invalid_grant_on_hourly_read_reported_once(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.token_error = "invalid_grant"
    for _ in range(2):
        with pytest.raises(google.GoogleError):
            await gmail.read_account(db, EMAIL, mailbox.api_for)
    (error,) = await errors(db, agent)
    assert gmail.READ_PROBLEM in error["body"] and "invalid_grant" in error["body"]
    mailbox.token_error = None
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


@db_test
async def test_invalid_grant_reported_once_process_survives(db, agent, mailbox):
    core = await db.core()
    mailbox.token_error = "invalid_grant"
    row = await trigger(db, agent, mailbox)  # one keep_watches pass
    await keep(db, mailbox.api_for, agent_id=agent["id"])  # nothing raised, nothing reported again
    errors = await db.select("messages", from_agent=agent["id"], to_agent=core["id"], kind="error")
    assert len(errors) == 1 and "invalid_grant" in errors[0]["body"] and EMAIL in errors[0]["body"]
    mailbox.token_error = None
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None


STOPPED = f"{gmail.PULL_STOPPED}(RuntimeError); the pull is started again within the hour."


@db_test
async def test_stale_stopped_text_does_not_hide_a_read_failure(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    await db.update("triggers", {"problem": STOPPED}, id=row["id"])  # left from a Pub/Sub outage
    mailbox.token_error = "invalid_grant"
    for _ in range(2):  # the hourly read: no notification comes to clear the stopped text
        with pytest.raises(google.GoogleError):
            await gmail.read_account(db, EMAIL, mailbox.api_for)
    (error,) = await errors(db, agent)
    assert gmail.READ_PROBLEM in error["body"] and "invalid_grant" in error["body"]
    assert (await db.select("triggers", id=row["id"]))[0]["problem"].startswith(gmail.READ_PROBLEM)


@db_test
async def test_notification_for_one_account_clears_stopped_text_of_another(db, agent, mailbox):
    await trigger(db, agent, mailbox)
    other = await db.insert(
        "triggers",
        {
            "agent_id": agent["id"],
            "kind": "gmail",
            "problem": STOPPED,
            "spec": {"account": f"o-{EMAIL}", "label": "INBOX"},
        },
    )
    await notify(db, mailbox, agent)  # for EMAIL: the shared stream works
    assert (await db.select("triggers", id=other["id"]))[0]["problem"] is None


@db_test
async def test_permission_lost_and_restored_by_watch_pass(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    await db.update("agents", {"permissions": {}}, id=agent["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])  # reported without waiting for mail
    (row,) = await db.select("triggers", id=row["id"])
    assert row["problem"].startswith(events.PERMISSION_PROBLEM + EMAIL)
    mailbox.add("m1", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert len(await errors(db, agent)) == 1
    assert await mail_events(db, row) == []
    await db.update("agents", {"permissions": {"google_accounts": [EMAIL]}}, id=agent["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert (await db.select("triggers", id=row["id"]))[0]["problem"] is None
    mailbox.add("m2", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["m2"]


@db_test
async def test_watch_renewed_after_a_day_not_before(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert mailbox.calls.count("POST /watch") == 1
    (row,) = await db.select("triggers", id=row["id"])
    old = (datetime.now(UTC) - timedelta(days=1, minutes=1)).isoformat()
    await db.update("triggers", {"cursor": {**row["cursor"], "watch_renewed_at": old}}, id=row["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert mailbox.calls.count("POST /watch") == 2
    (row,) = await db.select("triggers", id=row["id"])
    assert row["cursor"]["watch_renewed_at"] > old


@db_test
async def test_new_trigger_starts_at_its_own_cursor(db, agent, mailbox):
    mailbox.add("old", ["INBOX"])
    row = await trigger(db, agent, mailbox)
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == []
    mailbox.add("new", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["new"]


@db_test
async def test_two_triggers_one_history_read(db, agent, mailbox):
    inbox = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX", "Label_1"])
    work = await trigger(db, agent, mailbox, label="Label_1")
    mailbox.add("m2", ["INBOX", "Label_1"])
    mailbox.add("m3", ["Label_1"])
    mailbox.calls.clear()
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, inbox) == ["m1", "m2"]
    assert await mail_events(db, work) == ["m2", "m3"]
    history = [c for c in mailbox.calls if c == "GET /history"]
    assert len(history) == 2  # one read of three records, in two pages
    gets = sorted(c for c in mailbox.calls if c.startswith("GET /messages/"))
    assert gets == ["GET /messages/m1", "GET /messages/m2", "GET /messages/m3"]


@db_test
async def test_reenabled_trigger_skips_mail_of_the_disabled_period(db, agent, mailbox):
    """D-AR: mail that came while the trigger was disabled never fires, even when another trigger of the account
    kept reading (and moving) the account's history meanwhile."""
    paused = await trigger(db, agent, mailbox)
    other = await trigger(db, agent, mailbox)
    mailbox.add("before", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    await db.update("triggers", {"enabled": False}, id=paused["id"])
    mailbox.add("while", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)  # the other trigger reads on
    await db.update("triggers", {"enabled": True}, id=paused["id"])
    assert (await db.select("triggers", id=paused["id"]))[0]["cursor"] == {}
    await keep(db, mailbox.api_for, agent_id=agent["id"])  # the pass the enable wakes
    mailbox.add("after", ["INBOX"])
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, paused) == ["after", "before"]
    assert await mail_events(db, other) == ["after", "before", "while"]


@db_test
async def test_read_in_flight_does_not_write_over_a_reenable(db, agent, mailbox):
    """D-AR: the trigger is disabled and enabled again while its history read is in flight; the read's cursor write
    is skipped, so the reset stands."""
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX"])

    async def toggling(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/history"):
            await db.update("triggers", {"enabled": False}, id=row["id"])
            await db.update("triggers", {"enabled": True}, id=row["id"])
        return mailbox.handle(req)

    await gmail.read_account(db, EMAIL, lambda email: google.GoogleApi(email, httpx.MockTransport(toggling)))
    assert (await db.select("triggers", id=row["id"]))[0]["cursor"] == {}


@db_test
async def test_trigger_disabled_during_a_read_emits_nothing(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.add("m1", ["INBOX"])

    async def disabling(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/history"):
            await db.update("triggers", {"enabled": False}, id=row["id"])
        return mailbox.handle(req)

    await gmail.read_account(db, EMAIL, lambda email: google.GoogleApi(email, httpx.MockTransport(disabling)))
    assert await mail_events(db, row) == []


@db_test
async def test_trigger_removed_before_its_start_is_stored_is_skipped(db, agent, mailbox):
    """The start's compare-and-set finds no row: the read skips it instead of failing the whole account."""
    row = await db.insert(
        "triggers", {"agent_id": agent["id"], "kind": "gmail", "spec": {"account": EMAIL, "label": "INBOX"}}
    )

    async def removing(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/profile"):
            await db.delete("triggers", id=row["id"])
        return mailbox.handle(req)

    await gmail.read_account(db, EMAIL, lambda email: google.GoogleApi(email, httpx.MockTransport(removing)))
    assert await errors(db, agent) == []


@db_test
async def test_remove_last_gmail_trigger_stops_watch(db, agent, mailbox):
    first = await trigger(db, agent, mailbox)
    second = await trigger(db, agent, mailbox, label="Label_1")
    await store.remove(db, first["id"], mailbox.api_for)
    assert "POST /stop" not in mailbox.calls
    await store.remove(db, second["id"], mailbox.api_for)
    assert mailbox.calls.count("POST /stop") == 1


@db_test
async def test_watch_names_enabled_labels_with_include(db, agent, mailbox):
    await trigger(db, agent, mailbox)
    await trigger(db, agent, mailbox, label="Label_7")
    assert mailbox.watches[-1]["labelIds"] == ["INBOX", "Label_7"]
    assert mailbox.watches[-1]["labelFilterBehavior"] == "INCLUDE"
    assert mailbox.watches[-1]["topicName"].startswith("projects/")


@db_test
async def test_watch_renewed_when_label_set_changes(db, agent, mailbox):
    await trigger(db, agent, mailbox)
    assert len(mailbox.watches) == 1
    await trigger(db, agent, mailbox, label="Label_7")  # the next pass: a new label, so a new watch
    assert [w["labelIds"] for w in mailbox.watches] == [["INBOX"], ["INBOX", "Label_7"]]
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert len(mailbox.watches) == 2


@db_test
async def test_last_trigger_disabled_stops_watch(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    await db.update("triggers", {"enabled": False}, id=row["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert mailbox.calls.count("POST /stop") == 1
    mailbox.add("while", ["INBOX"])
    await db.update("triggers", {"enabled": True}, id=row["id"])
    await keep(db, mailbox.api_for, agent_id=agent["id"])
    assert len(mailbox.watches) == 2
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == []


@db_test
async def test_catch_up_delivers_old_mail_labelled_during_gap(db, agent, mailbox):
    row = await trigger(db, agent, mailbox, label="Label_7")
    (row,) = await db.select("triggers", id=row["id"])
    started = row["cursor"]["started_ms"]
    mailbox.add("old", ["INBOX"])
    mailbox.add("fresh", ["Label_7"])
    mailbox.messages["fresh"]["internalDate"] = str(started + 600_000)  # moves last_message_ms far ahead
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["fresh"]
    mailbox.add("ancient", ["Label_7"])
    mailbox.messages["ancient"]["internalDate"] = str(started - 5000)  # before the trigger existed
    mailbox.label("old", "Label_7")  # dated before last_message_ms, relabelled during the gap
    mailbox.gone = True
    mailbox.calls.clear()
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["fresh", "old"]
    assert mailbox.calls.count("GET /messages/fresh") == 1  # only the "after" query finds it: the second skips it
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    assert await mail_events(db, row) == ["fresh", "old"]


@db_test
async def test_catch_up_backfills_started_ms(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    (row,) = await db.select("triggers", id=row["id"])
    old = {k: v for k, v in row["cursor"].items() if k != "started_ms"}  # a row from before started_ms existed
    await db.update("triggers", {"cursor": old}, id=row["id"])
    mailbox.gone = True
    await gmail.read_account(db, EMAIL, mailbox.api_for)
    (row,) = await db.select("triggers", id=row["id"])
    assert row["cursor"]["started_ms"] == old["last_message_ms"]


class FakeDb:
    def __init__(self, account, rows=()):
        self.account, self.rows, self.reports = account, list(rows), []
        self.asked = 0
        self.error: Exception | None = None

    async def setting(self, key):
        self.asked += 1
        if self.error:
            raise self.error
        return {"project": "p", "topic": "t", "subscription": "s", "account": self.account}

    async def select(self, table, **where):
        return self.rows if table == "triggers" else []

    async def core(self):
        return {"id": "core"}

    async def superior(self, agent_id):
        return "core"

    async def insert(self, table, row):
        self.reports.append(row["body"])

    async def update(self, table, values, **where):
        for row in self.rows:
            if all(row.get(k) == v for k, v in where.items()):
                row.update(values)


async def test_stopped_pull_reported_once_and_cleared_by_a_notification(monkeypatch):
    outcome = {"error": RuntimeError("stream broke")}

    class Client:
        def __init__(self, credentials):
            pass

        def create_subscription(self, **kwargs):
            pass

        def subscribe(self, subscription, callback, flow_control):
            done = Future()
            if outcome["error"]:
                done.set_exception(outcome["error"])
            else:
                done.set_result(True)
            return done

        def close(self):
            pass

    monkeypatch.setattr(gmail, "SubscriberClient", Client)
    monkeypatch.setattr(gmail, "credentials", lambda email: SimpleNamespace(refresh_token="rt"))
    row = {"id": "t1", "agent_id": "a1", "kind": "gmail", "spec": {"account": EMAIL, "label": "INBOX"}, "problem": None}
    db = FakeDb("pub@example.com", [row])
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await gmail.pull(db)
    (report,) = db.reports  # each hourly attempt that fails alike is the same run of failures
    assert f"{gmail.PULL_PREFIX}stopped (RuntimeError)" in report
    outcome["error"] = None
    await gmail.pull(db)
    assert row["problem"].startswith(gmail.PULL_PREFIX)  # subscribe returning proves nothing yet

    async def read(*args):
        pass

    monkeypatch.setattr(gmail, "read_account", read)
    note = Note({"emailAddress": EMAIL, "historyId": 1})
    await asyncio.to_thread(gmail._callback(db, asyncio.get_running_loop()), note)
    assert note.acked == 1 and row["problem"] is None  # a notification came: the stream works


async def test_flow_control_has_no_default_caps(monkeypatch):
    seen = {}

    class Client:
        def __init__(self, credentials):
            seen["credentials"] = credentials

        def create_subscription(self, **kwargs):
            seen["create"] = kwargs

        def subscribe(self, subscription, callback, flow_control):
            seen["subscription"], seen["flow"] = subscription, flow_control
            done = Future()
            done.set_result(True)  # the stream ends at once
            return done

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr(gmail, "SubscriberClient", Client)
    monkeypatch.setattr(gmail, "credentials", lambda email: SimpleNamespace(refresh_token=f"rt:{email}"))
    await gmail.pull(FakeDb("pub@example.com"))
    defaults, flow = FlowControl(), seen["flow"]
    assert flow.max_messages > defaults.max_messages
    assert flow.max_bytes > defaults.max_bytes
    assert flow.max_lease_duration > defaults.max_lease_duration
    assert seen["create"] == {
        "name": "projects/p/subscriptions/s",
        "topic": "projects/p/topics/t",
        "ack_deadline_seconds": 600,
        "timeout": None,
    }
    assert (
        seen["subscription"] == "projects/p/subscriptions/s"
        and seen["credentials"].refresh_token == "rt:pub@example.com"
    )
    assert seen["closed"]


class Pulling(Future):
    """As the library's: `cancel` only starts the shutdown, and the future is done when that is over."""

    def __init__(self, log: list[str]):
        super().__init__()
        self.log, self.stuck = log, False

    def cancel(self) -> bool:
        self.log.append("cancel")
        if not self.done() and not self.stuck:
            threading.Timer(0.05, self._over).start()
        return True

    def _over(self) -> None:
        self.log.append("over")
        self.set_result(True)


class Stream:
    """A subscriber client whose stream stays open until it is broken or closed."""

    def __init__(self, credentials):
        self.log: list[str] = []
        self.token, self.done, self.callback, self.closed = credentials.refresh_token, Pulling(self.log), None, False

    def create_subscription(self, **kwargs):
        pass

    def subscribe(self, subscription, callback, flow_control):
        self.callback = callback
        return self.done

    def close(self):
        self.log.append("close")
        self.closed = True


@pytest.fixture
def streams(monkeypatch, mailbox):
    """The streams that were opened, oldest first; the keyring is `mailbox.vault`."""
    opened: list[Stream] = []

    def client(credentials):
        opened.append(Stream(credentials))
        return opened[-1]

    monkeypatch.setattr(gmail, "SubscriberClient", client)
    monkeypatch.setattr(gmail, "PULL_RETRY_SECONDS", 0.01)
    mailbox.vault["google:b@example.com"] = json.dumps({"refresh_token": "rt-b"})
    return opened


async def until(true) -> None:
    async with asyncio.timeout(10):
        while not true():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def pulled(db, streams):
    task = asyncio.create_task(gmail.pulling(db))
    try:
        await until(lambda: streams and streams[0].callback)
        yield
    finally:
        task.cancel()
        await asyncio.wait({task})


def gmail_row() -> dict:
    return {
        "id": "t1",
        "agent_id": "a1",
        "kind": "gmail",
        "spec": {"account": EMAIL, "label": "INBOX"},
        "problem": None,
    }


async def test_the_stream_follows_a_changed_account(streams, caplog):
    db = FakeDb(EMAIL, [gmail_row()])
    async with pulled(db, streams):
        db.account = "b@example.com"
        await until(lambda: len(streams) == 2 and streams[1].callback)
        assert [s.token for s in streams] == ["rt", "rt-b"] and streams[0].closed
    assert db.reports == [] and db.rows[0]["problem"] is None and not caplog.records  # the owner's own change
    assert [s.log for s in streams] == [["cancel", "over", "close"]] * 2  # the second one: `pulling` was cancelled


async def test_a_shutdown_that_never_ends_does_not_keep_the_client_open(streams, monkeypatch):
    monkeypatch.setattr(gmail, "PULL_CLOSE_SECONDS", 0.05, raising=False)
    async with pulled(FakeDb(EMAIL), streams):
        streams[0].done.stuck = True
    assert streams[0].log == ["cancel", "close"]


async def test_a_pull_that_keeps_failing_alike_is_logged_once(monkeypatch, caplog):
    """A missing Pub/Sub permission once filled 20 MB of log with one traceback every 30 s."""
    failures = [ValueError()] * 3 + [KeyError()] * 2
    done = asyncio.Event()

    async def pull(db):
        if failures:
            raise failures.pop(0)
        done.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(gmail, "pull", pull)
    monkeypatch.setattr(gmail, "PULL_RETRY_SECONDS", 0)
    task = asyncio.create_task(gmail.pulling(None))
    await asyncio.wait_for(done.wait(), 5)
    task.cancel()
    assert [r.exc_info[0] for r in caplog.records] == [ValueError, KeyError]


async def test_a_look_that_never_returns_does_not_hide_a_failed_stream(streams):
    db = FakeDb(EMAIL, [gmail_row()])
    looks = []

    async def setting(key):
        looks.append("began")
        try:
            await asyncio.Event().wait()
        finally:
            looks.append("ended")

    async with pulled(db, streams):
        db.setting = setting
        await until(lambda: looks)
        streams[0].done.set_exception(ValueError("stream broke"))
        await until(lambda: db.reports)
        assert looks[:2] == ["began", "ended"]
        await until(lambda: streams[0].closed)
    assert f"{gmail.PULL_STOPPED}(ValueError)" in db.reports[0]
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_the_stream_follows_a_new_sign_in_and_not_new_scopes(streams, mailbox):
    db = FakeDb(EMAIL, [gmail_row()])
    async with pulled(db, streams):
        mailbox.vault[f"google:{EMAIL}"] = json.dumps({"refresh_token": "rt", "scopes": ["x"]})
        looks = db.asked
        await until(lambda: db.asked >= looks + 3)
        assert len(streams) == 1
        mailbox.vault[f"google:{EMAIL}"] = json.dumps({"refresh_token": "rt-new", "scopes": ["x"]})
        await until(lambda: len(streams) == 2)
        assert [s.token for s in streams] == ["rt", "rt-new"] and streams[0].closed
    assert db.reports == []


async def test_a_failed_look_does_not_stop_the_stream_and_its_own_failure_is_reported(
    streams, mailbox, monkeypatch, caplog
):
    db = FakeDb(EMAIL, [gmail_row()])
    async with pulled(db, streams):
        db.error = RuntimeError("a-secret")
        await until(lambda: "RuntimeError" in caplog.text)

        def broken(service, name):
            raise KeyringError("a-secret")

        db.error = None
        with monkeypatch.context() as m:
            m.setattr(google.keyring, "get_password", broken)
            await until(lambda: "KeyringError" in caplog.text)
        assert len(streams) == 1 and not streams[0].closed and db.reports == []
        assert "a-secret" not in caplog.text
        streams[0].done.set_exception(ValueError("stream broke"))
        await until(lambda: len(streams) == 2)
    (report,) = db.reports
    assert f"{gmail.PULL_STOPPED}(ValueError)" in report


@db_test
async def test_mail_over_a_change_of_account_is_one_event_each(db, agent, mailbox, streams, monkeypatch):
    row = await trigger(db, agent, mailbox)
    pubsub = {"project": "p", "topic": "t", "subscription": "s", "account": EMAIL}

    class Settings:
        """The database with this test's own `google.pubsub`."""

        def __getattr__(self, name):
            return getattr(db, name)

        async def setting(self, key):
            return dict(pubsub)

    callback = gmail._callback
    monkeypatch.setattr(gmail, "_callback", lambda db, loop: callback(db, loop, mailbox.api_for, agent_id=agent["id"]))

    async def deliver(stream, *notes) -> None:
        for note in notes:
            await asyncio.to_thread(stream.callback, note)
        await asyncio.wait_for(asyncio.gather(*gmail._reads.tasks.values()), 30)

    async with pulled(Settings(), streams):
        mailbox.add("before", ["INBOX"])
        first = Note({"emailAddress": EMAIL, "historyId": mailbox.history_id})
        await deliver(streams[0], first)
        assert await mail_events(db, row) == ["before"]
        pubsub["account"] = "b@example.com"
        await until(lambda: streams[0].closed)
        mailbox.add("between", ["INBOX"])  # Pub/Sub keeps its notification for the next stream
        second = Note({"emailAddress": EMAIL, "historyId": mailbox.history_id})
        await until(lambda: len(streams) == 2 and streams[1].callback)
        await deliver(streams[1], first, second, second)  # `first` again: its ack was lost with the old stream
    assert await mail_events(db, row) == ["before", "between"]
    assert first.acked == 2 and second.acked == 2


@db_test
async def test_refused_watch_stop_does_not_hang_trigger_removal(db, agent, mailbox):
    row = await trigger(db, agent, mailbox)
    mailbox.stop_refused = True
    await asyncio.wait_for(store.remove(db, row["id"], mailbox.api_for), 10)
    assert mailbox.calls.count("POST /stop") == 1


async def test_stuck_account_does_not_block_another_accounts_push(monkeypatch):
    """The callback hands the account off and acks at once (I2): twelve notifications for a stuck account hold no
    callback thread, so the next account's push is read."""
    stuck, gate, read = asyncio.Event(), asyncio.Event(), []

    async def read_account(db, account, api_for=None):
        read.append(account)
        if account == "a@example.com":
            stuck.set()
            await gate.wait()

    monkeypatch.setattr(gmail, "read_account", read_account)
    db = FakeDb("pub@example.com")
    callback = gmail._callback(db, asyncio.get_running_loop())
    try:
        notes = [Note({"emailAddress": "a@example.com", "historyId": i}) for i in range(12)]
        notes.append(Note({"emailAddress": "b@example.com", "historyId": 1}))
        await asyncio.wait_for(asyncio.gather(*(asyncio.to_thread(callback, n) for n in notes)), 10)
        assert all(n.acked == 1 for n in notes)
        await asyncio.wait_for(stuck.wait(), 10)
        for _ in range(100):
            if "b@example.com" in read:
                break
            await asyncio.sleep(0.05)
        assert "b@example.com" in read
    finally:
        gate.set()
        await asyncio.gather(*gmail._reads.tasks.values())
    assert read.count("a@example.com") <= 2  # notifications during a read: one more read, not twelve


async def test_a_failed_read_is_tried_again_by_the_next_pass(monkeypatch, caplog):
    broken, reads = [True], []

    async def read_account(db, account, api_for=None):
        reads.append(account)
        if broken:
            raise httpx.ConnectError("no network")

    monkeypatch.setattr(gmail, "read_account", read_account)
    monkeypatch.setattr(gmail, "_reads", events.KeyWorker("reading Gmail of"))
    db = FakeDb("pub@example.com")

    async def settled(step):
        await step
        await asyncio.gather(*gmail._reads.tasks.values())

    await settled(gmail._notified(db, EMAIL, None))
    await settled(gmail.keep_watches(db))
    assert len(reads) == 2 and gmail._reads.failed == {EMAIL}
    assert [bool(r.exc_info) for r in caplog.records] == [True, False]  # one traceback per run of failures
    broken.clear()
    await settled(gmail.keep_watches(db))
    await settled(gmail.keep_watches(db))
    assert len(reads) == 3 and gmail._reads.failed == set()
