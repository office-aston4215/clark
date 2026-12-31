"""Gmail triggers (D-AI, D-AJ): a Pub/Sub streaming pull wakes `read_account`, which reads the account's history once
for all its triggers. Watches are renewed on every trigger change and every 30 s safety read; the hourly check
reads every account as the safety net. A failed read is tried again at the next 30 s pass. Each account
is kept and read by its own task (D-AV).

A gmail trigger's cursor: {history_id, last_message_ms, started_ms, watch_renewed_at, watch_labels}. Cursors
change only under the account's lock, and only the cursor column is written."""

import asyncio
import concurrent.futures
import contextlib
import email.utils
import functools
import json
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from google.api_core.exceptions import AlreadyExists
from google.cloud.pubsub_v1 import SubscriberClient
from google.cloud.pubsub_v1.types import FlowControl

from clark.kernel.events import reason
from clark.kernel.google import GoogleError, NotConnected, credentials, mail_body
from clark.kernel.google import api_for as _api
from clark.trigger import events
from clark.trigger.events import store_cursor as _store

log = logging.getLogger("clark.trigger.gmail")

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
RENEW_AFTER = timedelta(days=1)  # a Gmail watch older than this is renewed
PAGE = 500  # the most history records or message ids Google puts on one page (its default is 100)
CATCH_UP_DAYS = 30  # after a 404 the label is also searched this far back (mail relabelled during the gap)
ACK_DEADLINE_SECONDS = 600  # the largest Pub/Sub accepts
INT64_MAX = 2**63 - 1  # max_outstanding_messages/bytes are int64 in StreamingPullRequest
# No caps (D-Z): the library's defaults are 1000 messages, 100 MiB and a 1 h lease.
FLOW = FlowControl(max_bytes=INT64_MAX, max_messages=INT64_MAX, max_lease_duration=math.inf)
PULL_RETRY_SECONDS = 30  # a stopped or never started pull is started again this long after
PULL_CLOSE_SECONDS = 10  # the longest wait for a stream's shutdown, which sends the last acknowledgements
PULL_PREFIX = "Gmail notifications "  # the start of pull's own problem texts
PULL_PROBLEM = f"{PULL_PREFIX}are not read: connect the Pub/Sub account on the Connections page."
PULL_STOPPED = f"{PULL_PREFIX}stopped "  # set on every gmail row; an account's own watch or read text replaces it
WATCH_PROBLEM = "The Gmail watch for "  # the start of keep_watches' own problem text
READ_PROBLEM = "Reading the Gmail history of "  # the start of read_account's own problem text


_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_rows = functools.partial(events.rows, kind="gmail")
_keeping: dict[str, asyncio.Task] = {}  # one task per account: a pass skips an account whose task still runs (D-AV)
_reads = events.KeyWorker("reading Gmail of")  # one read task per account; a notification during a read reads again


async def _start(db, api, rows: list[dict]) -> None:
    """A new trigger starts at the account's current history: mail from before it never fires."""
    if rows:
        history_id = (await api.call("GET", f"{GMAIL}/profile"))["historyId"]
        now_ms = int(time.time() * 1000)
        for row in rows:
            await _store(db, row, history_id=history_id, last_message_ms=now_ms, started_ms=now_ms)


def _wanted(message: dict, senders: list[str] | None) -> bool:
    """Whether the mail is from one of spec.from: an address, or `@domain` for everyone there."""
    if not senders:
        return True
    headers = (message.get("payload") or {}).get("headers") or []
    found = email.utils.getaddresses([h["value"] for h in headers if h["name"].lower() == "from"])
    return any(a.lower() in senders or a.lower()[a.rfind("@") :] in senders for _, a in found if "@" in a)


async def _deliver(db, api, row: dict, ids, fetched: dict, since_ms: int = 0) -> int:
    """Emits each message once for the trigger; returns its newest internalDate. Mail dated before `since_ms` is
    skipped."""
    last = row["cursor"].get("last_message_ms", 0)
    for message_id in dict.fromkeys(ids):
        if message_id not in fetched:
            try:
                fetched[message_id] = await api.call("GET", f"{GMAIL}/messages/{message_id}", params={"format": "full"})
            except GoogleError as e:
                if e.status != 404:
                    raise
                fetched[message_id] = None  # deleted before it was read
        message = fetched[message_id]
        if message is None or int(message.get("internalDate", 0)) < since_ms:
            continue
        payload = {
            "account": row["spec"]["account"],
            "message_id": message_id,
            "thread_id": message.get("threadId"),
            "label": row["spec"]["label"],
        }
        if _wanted(message, row["spec"].get("from")):
            await events.emit(db, row, dedup=message_id, body=mail_body(message), payload=payload)
        last = max(last, int(message.get("internalDate", 0)))
    return last


async def keep_watches(db, api_for=_api, **where) -> None:
    """One pass: starts new triggers' cursors and renews each account's watch when one is older than a day.
    `where` narrows the rows (tests: one Agent's only). Each account runs as its own task, so one stalled
    connection holds up only its own account (D-AV). The pass ends by retrying the reads that failed."""
    accounts = dict.fromkeys(r["spec"]["account"] for r in await _rows(db, **where))
    accounts |= dict.fromkeys(r["spec"]["account"] for r in await _stoppable(db, **where))
    await events.spawn(_keeping, accounts, lambda account: _keep_account(db, account, api_for, where))

    async def again(account: str) -> None:
        try:
            await read_account(db, account, api_for)
        except Exception as e:  # noqa: BLE001 - one line and not a traceback every 30 s; the first failure has one
            log.warning("reading Gmail of %s failed again: %s", account, reason(e))
            _reads.failed.add(account)

    await _reads.retry(again)


async def _stoppable(db, account: str | None = None, **where) -> list[dict]:
    """Disabled gmail rows whose cursor still says a watch is on."""
    found = await db.select("triggers", kind="gmail", enabled=False, **where)
    return [
        r for r in found if r["cursor"].get("watch_renewed_at") and (account is None or r["spec"]["account"] == account)
    ]


async def _keep_account(db, account: str, api_for, where: dict) -> None:
    """Each failure is reported and retried by the next pass; nothing raises."""
    async with _locks[account]:
        try:
            rows = await _rows(db, account, **where)
            group = [r for r in rows if await events.permitted(db, r)]  # an unpermitted trigger gets no watch
        except Exception:  # DB down: the next pass tries again
            log.exception("reading the gmail triggers of %s failed", account)
            return
        if not rows:
            await stop(db, account, api_for, await _stoppable(db, account, **where))
        if group:
            try:
                await _renew(db, api_for(account), group)
            except Exception as e:  # noqa: BLE001 - any failure is reported to the superior, then retried
                log.warning("gmail watch for %s failed: %s", account, reason(e))
                text = (
                    f"{WATCH_PROBLEM}{account} failed ({reason(e)}); it is tried again every 30 s and on "
                    "every change to a gmail trigger."
                )
                await events.report(db, group, WATCH_PROBLEM, text, PULL_STOPPED)
                return
            await events.clear(db, group, WATCH_PROBLEM)


async def stop(db, account: str, api_for, rows: list[dict], *, retry: bool = True) -> None:
    """The account's last enabled trigger is gone or disabled: the watch stops. A failed stop is tried again by the
    next pass (the cursors keep `watch_renewed_at`). `retry=False`: one attempt, for a caller that must not wait out
    Google's backoff."""
    if not rows:
        return
    try:
        await api_for(account).call("POST", f"{GMAIL}/stop", idempotent=True, retry=retry)
    except Exception as e:  # noqa: BLE001 - logged, then retried by the next pass
        log.warning("stopping the gmail watch of %s failed: %s", account, reason(e))
        return
    for row in rows:
        await _store(db, row, watch_renewed_at=None, watch_labels=None)


async def _renew(db, api, group: list[dict]) -> None:
    await _start(db, api, [r for r in group if not r["cursor"].get("history_id")])
    cutoff = datetime.now(UTC) - RENEW_AFTER
    # (unpermitted rows are not in `group`: their label is not watched)
    labels = sorted({r["spec"]["label"] for r in group})
    if any(
        not r["cursor"].get("watch_renewed_at")
        or datetime.fromisoformat(r["cursor"]["watch_renewed_at"]) < cutoff
        or r["cursor"].get("watch_labels") != labels
        for r in group
    ):
        pubsub = await db.setting("google.pubsub")
        topic = f"projects/{pubsub['project']}/topics/{pubsub['topic']}"
        await api.call(
            "POST",
            f"{GMAIL}/watch",
            json={"topicName": topic, "labelIds": labels, "labelFilterBehavior": "INCLUDE"},
            idempotent=True,
        )
        now = datetime.now(UTC).isoformat()
        for row in group:
            await _store(db, row, watch_renewed_at=now, watch_labels=labels)


async def read_account(db, account: str, api_for=_api) -> None:
    """Reads the account's new history once for all its triggers and emits each trigger's mail. A failure is
    reported to the superior once per run of failures and raised; the cursors have not moved, so the next read
    resumes."""
    async with _locks[account]:
        rows = await _rows(db, account)
        if not rows:
            return
        try:
            await _read(db, api_for(account), rows)
        except Exception as e:
            text = (
                f"{READ_PROBLEM}{account} failed ({reason(e)}); it is read again every 30 s "
                "and on the next notification."
            )
            await events.report(db, rows, READ_PROBLEM, text, PULL_STOPPED)
            raise
        await events.clear(db, rows, READ_PROBLEM)


async def _read(db, api, rows: list[dict]) -> None:
    await _start(db, api, [r for r in rows if not r["cursor"].get("history_id")])
    rows = [r for r in rows if r["cursor"].get("history_id")]  # a start not stored: the row changed or went meanwhile
    if not rows:
        return
    start = min(int(r["cursor"]["history_id"]) for r in rows)
    records, latest = [], start
    try:
        params = {"startHistoryId": str(start), "historyTypes": ["messageAdded", "labelAdded"], "maxResults": PAGE}
        async for page in api.pages(f"{GMAIL}/history", params):
            records += page.get("history") or []
            latest = max(latest, int(page["historyId"]))
    except GoogleError as e:
        if e.status != 404:
            raise
        await _catch_up(db, api, rows)
        return
    fetched: dict = {}
    for row in rows:
        label, mine = row["spec"]["label"], int(row["cursor"]["history_id"])
        ids = []
        for record in records:
            if int(record["id"]) <= mine:
                continue
            ids += [
                a["message"]["id"]
                for a in record.get("messagesAdded") or []
                if label in a["message"].get("labelIds", [])
            ]
            ids += [a["message"]["id"] for a in record.get("labelsAdded") or [] if label in a.get("labelIds", [])]
        last = await _deliver(db, api, row, ids, fetched)
        started = row["cursor"].get("started_ms", row["cursor"]["last_message_ms"])  # backfilled on the first read
        await _store(db, row, history_id=str(max(mine, latest)), last_message_ms=last, started_ms=started)


async def _catch_up(db, api, rows: list[dict]) -> None:
    """The history is gone (404): search each trigger's label since its last mail. The profile's id is taken first,
    so nothing between the search and the next history read is dropped."""
    history_id = (await api.call("GET", f"{GMAIL}/profile"))["historyId"]
    fetched: dict = {}
    for row in rows:
        cursor = row["cursor"]
        label = row["spec"]["label"]
        ids = await _search(api, label, f"after:{cursor['last_message_ms'] // 1000 - 1}")
        last = await _deliver(db, api, row, reversed(ids), fetched)  # the list is newest first
        # Mail relabelled during the gap is older than last_message_ms: search the last CATCH_UP_DAYS too, minus what
        # was delivered, and only mail dated from the trigger's start (older mail never fires, D-AR).
        since = datetime.now(UTC) - timedelta(days=CATCH_UP_DAYS)
        delivered = await db.select(
            "events", columns="dedup_key", gt={"created_at": since.isoformat()}, trigger_id=row["id"]
        )
        seen = {e["dedup_key"].rsplit(":", 1)[-1] for e in delivered}
        started = cursor.get("started_ms", cursor["last_message_ms"])  # a row from before started_ms: its first read
        # not the 30 days before a new trigger: read only to be skipped
        after = max(int(since.timestamp()), started // 1000 - 1)
        older = [i for i in await _search(api, label, f"after:{after}") if i not in seen]
        last = max(last, await _deliver(db, api, row, reversed(older), fetched, since_ms=started))
        await _store(db, row, history_id=history_id, last_message_ms=last, started_ms=started)


async def _search(api, label: str, q: str) -> list[str]:
    ids = []
    async for page in api.pages(f"{GMAIL}/messages", {"labelIds": [label], "q": q, "maxResults": PAGE}):
        ids += [m["id"] for m in page.get("messages") or []]
    return ids


def _callback(db, loop: asyncio.AbstractEventLoop, api_for=_api, **where):
    """The streaming pull callback (a library thread): hand the account to the process loop, then ack at once. A
    read waits on Google without end, and must not hold one of the subscriber's callback threads. A failed read is
    reported by read_account: the cursors have not moved, so the next notification or the hourly read resumes from
    the stored history id. `where` narrows the rows whose pull text is cleared (tests: one Agent's only)."""

    def callback(message) -> None:
        try:
            note = json.loads(message.data)
            asyncio.run_coroutine_threadsafe(_notified(db, note["emailAddress"], api_for, **where), loop).result()
        except Exception:  # logged; the next read resumes, see above
            log.exception("gmail notification failed; the next read resumes from the stored history id")
        message.ack()

    return callback


async def _notified(db, account: str, api_for, **where) -> None:
    """A notification came, so the shared stream works: a stopped pull's text is over on every gmail trigger, of
    every account. (Only a notification proves it: `subscribe` returns before the stream has connected.) The update
    matches the text it read, so a text another writer stored meanwhile is kept. The account's read runs as its own
    task; a notification that comes while it runs makes it read once more."""
    for row in await _rows(db, **where):
        if (row.get("problem") or "").startswith(PULL_PREFIX):
            await db.update("triggers", {"problem": None}, id=row["id"], problem=row["problem"])
    await _reads.wake([account], lambda a: read_account(db, a, api_for))


async def _changed(db, pubsub: dict, refresh_token: str | None) -> None:
    """Returns when the owner took another account for the stream, or signed in to it again. A look that fails is no
    change."""
    while True:
        await asyncio.sleep(PULL_RETRY_SECONDS)
        try:
            if await db.setting("google.pubsub") != pubsub:
                return
            if (await asyncio.to_thread(credentials, pubsub["account"])).refresh_token != refresh_token:
                return
        except NotConnected:  # signed out
            return
        except Exception as e:  # noqa: BLE001 - logged; the stream goes on and the next look tries again
            log.warning("looking for a change of the Pub/Sub account failed: %s", reason(e))


def _close(client, future) -> None:
    """Ends the stream, then closes its client. `cancel` only starts the shutdown; the future is done when it is over.
    In one thread, so a second cancel of `pull` does not leave the client open."""
    if future is not None:
        future.cancel()
        concurrent.futures.wait([future], PULL_CLOSE_SECONDS)
    client.close()


async def pull(db) -> None:
    """Streams the Gmail subscription until it fails or its account or sign-in changes. Without a Pub/Sub account every
    gmail trigger gets a problem."""
    pubsub = await db.setting("google.pubsub")
    try:
        if not pubsub.get("account"):
            raise GoogleError("no_pubsub_account")
        creds = credentials(pubsub["account"])
        refresh_token = creds.refresh_token  # as it is now: a refresh may put another one into `creds`
    except GoogleError:
        await events.report(db, await _rows(db), PULL_PREFIX, PULL_PROBLEM, same=PULL_PROBLEM)
        return
    subscription = f"projects/{pubsub['project']}/subscriptions/{pubsub['subscription']}"
    topic = f"projects/{pubsub['project']}/topics/{pubsub['topic']}"
    client = SubscriberClient(credentials=creds)
    future = None
    try:
        with contextlib.suppress(AlreadyExists):
            await asyncio.to_thread(
                client.create_subscription,
                name=subscription,
                topic=topic,
                ack_deadline_seconds=ACK_DEADLINE_SECONDS,
                timeout=None,
            )
        future = client.subscribe(subscription, _callback(db, asyncio.get_running_loop()), flow_control=FLOW)
        await events.clear(db, await _rows(db), PULL_PROBLEM)  # an account reads the subscription now
        stream = asyncio.wrap_future(future)
        change = asyncio.create_task(_changed(db, pubsub, refresh_token))
        try:
            await asyncio.wait({stream, change}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            change.cancel()
            await asyncio.wait({change})
        if stream.done():
            await stream  # raises what it failed with; after a change `pulling` starts the next one
    except Exception as e:
        text = f"{PULL_STOPPED}({reason(e)}); the pull is started again every {PULL_RETRY_SECONDS} s."
        await events.report(db, await _rows(db), PULL_PREFIX, text, same=PULL_STOPPED)
        raise
    finally:
        await asyncio.to_thread(_close, client, future)


async def pulling(db) -> None:
    logged = None  # the failure logged last: one that lasts is not logged again every PULL_RETRY_SECONDS
    while True:
        try:
            await pull(db)
            logged = None
        except Exception as e:
            if reason(e) != logged:
                log.exception("the Gmail Pub/Sub pull stopped; it is started again every %s s", PULL_RETRY_SECONDS)
                logged = reason(e)
        await asyncio.sleep(PULL_RETRY_SECONDS)


async def _read_all(db) -> None:
    await _reads.wake(
        dict.fromkeys(r["spec"]["account"] for r in await _rows(db)), lambda account: read_account(db, account)
    )


async def checks(db) -> None:
    """`keep_watches` on every change to a gmail trigger and every 30 s; every account is read every hour."""
    await events.checks(db, "gmail", keep_watches, _read_all)
