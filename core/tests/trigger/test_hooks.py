import asyncio
import hashlib
import hmac
import tempfile
import uuid
from contextlib import asynccontextmanager

import httpx

from clark.trigger import calendar, hooks


@asynccontextmanager
async def listening(route):
    server = await hooks.serve(route, port=0)
    try:
        yield server
    finally:
        server.close()


def port_of(server) -> int:
    return server.sockets[0].getsockname()[1]


async def post(server, path: str, headers: dict | None = None, body: bytes = b"{}") -> int:
    port = port_of(server)
    async with httpx.AsyncClient(timeout=None) as client:
        return (await client.post(f"http://127.0.0.1:{port}{path}", content=body, headers=headers)).status_code


async def test_listener_404_unknown_path():
    async with listening(hooks.route(None)) as server:
        assert await post(server, "/hooks/other") == 404
        assert await post(server, "/elsewhere") == 404


class FakeDb:
    def __init__(self, triggers):
        self.triggers, self.events = triggers, []

    async def select(self, table, order=None, **where):
        rows = self.triggers if table == "triggers" else [{"id": "a1", "slug": "a"}]
        return [r for r in rows if all(r.get(k) == v for k, v in where.items())]

    async def insert_new(self, table, row, key):
        if any(e[key] == row[key] for e in self.events):
            return None
        self.events.append(row)
        return row


SECRET = "s3cret"


def webhook(monkeypatch, auth="hmac", **fields):
    row = {
        "id": str(uuid.uuid4()),
        "agent_id": "a1",
        "kind": "webhook",
        "enabled": True,
        "spec": {"auth": auth},
        **fields,
    }
    monkeypatch.setattr(hooks.keyring, "get_password", lambda s, n: SECRET if n == f"webhook:{row['id']}" else None)
    return row, FakeDb([row])


def signed(body: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def test_webhook_hmac(monkeypatch):
    row, db = webhook(monkeypatch)
    body = b'{"a": 1}'
    headers = {"x-clark-signature": "sha256=" + signed(body), "content-type": "application/json"}
    async with listening(hooks.route(db)) as server:
        assert await post(server, f"/hooks/w/{row['id']}", headers, body) == 202
        (event,) = db.events
        assert event["body"] == f'Webhook {row["id"]}\napplication/json\n{{"a": 1}}'
        assert event["dedup_key"] == f"webhook:{row['id']}:{hashlib.sha256(body).hexdigest()}"
        # no prefix
        assert await post(server, f"/hooks/w/{row['id']}", {"x-clark-signature": signed(body)}, body) == 202
        assert len(db.events) == 1  # the same body is the same delivery


async def test_webhook_refusals_are_404(monkeypatch):
    row, db = webhook(monkeypatch)
    off, db_off = webhook(monkeypatch, enabled=False)
    other, db_other = webhook(monkeypatch, kind="gmail")
    monkeypatch.setattr(hooks.keyring, "get_password", lambda s, n: SECRET)
    async with listening(hooks.route(db)) as server:
        for headers in (
            {},
            {"x-clark-signature": signed(b"x", "other")},
            {"x-clark-token": SECRET},
        ):
            assert await post(server, f"/hooks/w/{row['id']}", headers, b"x") == 404
        assert await post(server, "/hooks/w/not-an-id", {}, b"x") == 404
        assert await post(server, f"/hooks/w/{uuid.uuid4()}", {}, b"x") == 404
        monkeypatch.setattr(hooks.keyring, "get_password", lambda s, n: None)  # no secret
        assert await post(server, f"/hooks/w/{row['id']}", {"x-clark-signature": signed(b"x")}, b"x") == 404
    for gone, gone_db in ((off, db_off), (other, db_other)):
        monkeypatch.setattr(hooks.keyring, "get_password", lambda s, n: SECRET)
        async with listening(hooks.route(gone_db)) as server:
            assert await post(server, f"/hooks/w/{gone['id']}", {"x-clark-signature": signed(b"x")}, b"x") == 404
    assert db.events == db_off.events == db_other.events == []


async def test_webhook_token_and_delivery_id(monkeypatch):
    row, db = webhook(monkeypatch, auth="token")
    url = f"/hooks/w/{row['id']}"
    async with listening(hooks.route(db)) as server:
        assert await post(server, url, {"x-clark-token": "wrong"}, b"x") == 404
        assert await post(server, url, {"x-clark-signature": signed(b"x")}, b"x") == 404
        headers = {"x-clark-token": SECRET, "x-clark-delivery": "d1"}
        assert await post(server, url, headers, b"one") == 202
        assert await post(server, url, headers, b"two") == 202
    assert len(db.events) == 1 and db.events[0]["dedup_key"] == f"webhook:{row['id']}:d1"


async def test_webhook_non_utf8_body(monkeypatch):
    row, db = webhook(monkeypatch)
    body = b"ok \xff\xfe end"
    async with listening(hooks.route(db)) as server:
        assert await post(server, f"/hooks/w/{row['id']}", {"x-clark-signature": signed(body)}, body) == 202
    assert db.events[0]["body"].endswith("ok �� end")


async def raw(server, request: bytes, wait: float | None = None) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(server))
    writer.write(request)
    await writer.drain()
    if wait:  # the reply must come although the body never does
        reply = await asyncio.wait_for(reader.readline(), wait)
    else:
        reply = await reader.read()  # the server closes (or the reply carries Content-Length 0)
    writer.close()
    return reply.split(b"\r\n")[0]


def recording(bodies: list, auth="token") -> hooks.Route:
    """A route that admits every path and keeps what it was given."""

    async def admit(path, headers):
        return hooks.Gate({}, "k", auth, headers)

    async def deliver(gate, body):
        bodies.append(body)
        return 202

    return hooks.Route(admit, deliver)


async def test_listener_request_edge_cases():
    seen = []
    async with listening(recording(seen)) as server:
        head = b"POST /x HTTP/1.1\r\nHost: h\r\nConnection: close\r\n"
        assert b" 400 " in await raw(server, head + b"Content-Length: abc\r\n\r\n")
        assert b" 400 " in await raw(server, head + b"Content-Length: -5\r\n\r\n")
        chunked = head + b"Transfer-Encoding: chunked\r\n\r\n4\r\nWiki\r\n5;ext=1\r\npedia\r\n0\r\n\r\n"
        assert b" 202 " in await raw(server, chunked)
        assert b" 400 " in await raw(server, head + b"Transfer-Encoding: chunked\r\n\r\nzz\r\n")
        assert seen == [b"Wikipedia"]
        for method in ("GET", "PUT", "DELETE"):
            assert b" 404 " in await raw(server, f"{method} /hooks/w/x HTTP/1.1\r\nConnection: close\r\n\r\n".encode())


async def test_chunk_size_must_be_plain_hex():
    async with listening(recording([])) as server:
        head = b"POST /x HTTP/1.1\r\nHost: h\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n"
        for size in (b"-5", b"+4", b"0x4", b"4_0", b" "):  # int(..., 16) takes all but the last
            assert b" 400 " in await raw(server, head + size + b"\r\nWiki\r\n0\r\n\r\n"), size
        assert b" 202 " in await raw(server, head + b"4 \r\nWiki\r\n0\r\n\r\n")  # whitespace before CRLF


async def test_listener_503_on_handler_error():
    seen = []

    async def admit(path, headers):
        seen.append((path, headers["x-goog-channel-id"]))
        raise RuntimeError("database down")

    async with listening(hooks.Route(admit, None)) as server:
        status = await post(server, "/hooks/calendar?x=1", {"X-Goog-Channel-ID": "c1"}, b"abc")
    assert status == 503
    assert seen == [("/hooks/calendar", "c1")]


HEADS = "POST /hooks/w/{} HTTP/1.1\r\nHost: h\r\nConnection: close\r\nContent-Length: {}\r\n{}\r\n"


async def test_unknown_trigger_body_not_read(monkeypatch):
    _row, db = webhook(monkeypatch)
    async with listening(hooks.route(db)) as server:
        request = HEADS.format(uuid.uuid4(), 50 * 1024 * 1024, "").encode()  # the 50 MiB never comes
        assert b" 404 " in await raw(server, request, wait=5)
        request = HEADS.format("not-an-id", 50 * 1024 * 1024, "").encode()
        assert b" 404 " in await raw(server, request, wait=5)


async def test_bad_token_body_not_read(monkeypatch):
    row, db = webhook(monkeypatch, auth="token")
    async with listening(hooks.route(db)) as server:
        request = HEADS.format(row["id"], 50 * 1024 * 1024, "x-clark-token: wrong\r\n").encode()
        assert b" 404 " in await raw(server, request, wait=5)
    assert db.events == []


async def test_large_hmac_body_bad_signature_spool_deleted(monkeypatch):
    row, db = webhook(monkeypatch)
    spools = []

    class Spy(tempfile.SpooledTemporaryFile):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spools.append(self)

    monkeypatch.setattr(hooks.tempfile, "SpooledTemporaryFile", Spy)
    body = b"z" * (3 * 1024 * 1024)
    async with listening(hooks.route(db)) as server:
        assert await post(server, f"/hooks/w/{row['id']}", {"x-clark-signature": signed(body, "other")}, body) == 404
    (spool,) = spools
    assert spool._rolled and spool.closed  # it reached the disk and was deleted
    assert db.events == []


async def test_large_hmac_body_good_signature_delivered_whole(monkeypatch):
    row, db = webhook(monkeypatch)
    body = b"z" * (3 * 1024 * 1024)
    async with listening(hooks.route(db)) as server:
        assert await post(server, f"/hooks/w/{row['id']}", {"x-clark-signature": signed(body)}, body) == 202
    (event,) = db.events
    assert event["body"].endswith("z" * len(body)) and event["dedup_key"].endswith(hashlib.sha256(body).hexdigest())


async def test_chunked_body_still_works(monkeypatch):
    row, db = webhook(monkeypatch)
    body = b"Wikipedia"
    request = (
        f"POST /hooks/w/{row['id']} HTTP/1.1\r\nHost: h\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n"
        f"x-clark-signature: {signed(body)}\r\n\r\n4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"
    ).encode()
    async with listening(hooks.route(db)) as server:
        assert b" 202 " in await raw(server, request)
    assert db.events[0]["body"].endswith("Wikipedia")


async def test_many_slow_clients_queue_not_refused(monkeypatch):
    row, db = webhook(monkeypatch, auth="token")

    async def slow(server, n: int) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", port_of(server))
        writer.write(HEADS.format(row["id"], 2, f"x-clark-token: {SECRET}\r\nx-clark-delivery: d{n}\r\n").encode())
        await writer.drain()
        await asyncio.sleep(0.3)
        writer.write(b"{}")
        reply = await asyncio.wait_for(reader.read(), 30)
        writer.close()
        return reply.split(b"\r\n")[0]

    async with listening(hooks.route(db)) as server:
        replies = await asyncio.gather(*(slow(server, n) for n in range(40)))
    assert all(b" 202 " in r for r in replies) and len(db.events) == 40


async def test_silent_senders_do_not_block_a_real_one(monkeypatch):
    """More than HOOK_CONNECTIONS connections that send no head or half a head hold nobody up."""
    row, db = webhook(monkeypatch)
    starts = [b"", b"POST /hooks/w/x HTTP/1.1\r\nHost: h\r\n"]
    async with listening(hooks.route(db)) as server:
        writers = []
        for start in starts * hooks.HOOK_CONNECTIONS:
            _, writer = await asyncio.open_connection("127.0.0.1", port_of(server))
            writer.write(start)
            await writer.drain()
            writers.append(writer)
        await asyncio.sleep(0.1)
        try:
            headers = {"x-clark-signature": signed(b"{}")}
            assert await asyncio.wait_for(post(server, f"/hooks/w/{row['id']}", headers), 5) == 202
        finally:
            for writer in writers:
                writer.close()


async def test_few_unverified_bodies_are_read_at_once(monkeypatch):
    """Whoever knows an HMAC webhook's address but not its secret can fill HOOK_CONNECTIONS spools, no more; the rest
    wait. A token webhook, whose sender is known before its body, and a calendar notification do not."""
    row, db = webhook(monkeypatch)
    known, _ = webhook(monkeypatch, auth="token")
    db.triggers.append(known)
    monkeypatch.setattr(hooks.keyring, "get_password", lambda s, n: SECRET)

    async def notified(db, headers):
        return 200

    monkeypatch.setattr(calendar, "on_notification", notified)
    reading, most, body = 0, 0, hooks._Request.body

    async def counted(self, gate):
        nonlocal reading, most
        if gate.auth == "token":
            return await body(self, gate)
        reading += 1
        most = max(most, reading)
        try:
            return await body(self, gate)
        finally:
            reading -= 1

    monkeypatch.setattr(hooks._Request, "body", counted)
    async with listening(hooks.route(db)) as server:
        slow = []
        for _ in range(hooks.HOOK_CONNECTIONS + 8):
            reader, writer = await asyncio.open_connection("127.0.0.1", port_of(server))
            writer.write(HEADS.format(row["id"], 2, "x-clark-signature: " + signed(b"{}") + "\r\n").encode())
            await writer.drain()
            slow.append((reader, writer))
        try:
            await asyncio.sleep(0.2)
            assert reading == hooks.HOOK_CONNECTIONS
            assert await asyncio.wait_for(post(server, "/hooks/calendar"), 5) == 200
            url = f"/hooks/w/{known['id']}"
            assert await asyncio.wait_for(post(server, url, {"x-clark-token": SECRET}), 5) == 202
            for _, writer in slow:
                writer.write(b"{}")
            replies = await asyncio.wait_for(asyncio.gather(*(reader.read() for reader, _ in slow)), 5)
            assert all(b" 202 " in reply for reply in replies)  # those that waited are served, none is refused
        finally:
            for _, writer in slow:
                writer.close()
    assert most == hooks.HOOK_CONNECTIONS and reading == 0


async def test_work_is_still_done_by_a_few_at_once():
    """What Clark itself does for a request (the check, the delivery) stays bounded by HOOK_CONNECTIONS."""
    now, most = 0, 0

    async def work(result):
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.02)
        now -= 1
        return result

    route = hooks.Route(lambda path, headers: work(hooks.Gate({}, "k", "token", headers)), lambda gate, body: work(202))
    async with listening(route) as server:
        assert await asyncio.gather(*(post(server, "/x") for _ in range(60))) == [202] * 60
    assert most == hooks.HOOK_CONNECTIONS


async def test_socket_closed_after_refusal(monkeypatch):
    row, db = webhook(monkeypatch, auth="token")
    async with listening(hooks.route(db)) as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port_of(server))
        head = HEADS.format(row["id"], 5, "x-clark-token: wrong\r\n").replace("Connection: close\r\n", "")
        writer.write(head.encode())  # keep-alive; the 5 body bytes never come
        await writer.drain()
        reply = await asyncio.wait_for(reader.read(), 5)  # EOF: the server closed instead of waiting
        writer.close()
    assert b" 404 " in reply.split(b"\r\n")[0]


async def test_silence_is_cut_but_a_slow_sender_is_not(monkeypatch):
    row, db = webhook(monkeypatch, auth="token")
    monkeypatch.setattr(hooks, "HOOK_SILENCE_SECONDS", 1)
    async with listening(hooks.route(db)) as server:
        port = port_of(server)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"POST /hooks/w/x HTTP/1.1\r\nHost: h\r\n")  # then nothing
        await writer.drain()
        await asyncio.wait_for(reader.read(), 5)  # the server gives up and closes
        writer.close()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(HEADS.format(row["id"], 4, f"x-clark-token: {SECRET}\r\n").encode())
        for piece in (b"a", b"b", b"c", b"d"):  # 1.2 s in all, more than the limit, but never silent for 1 s
            await asyncio.sleep(0.3)
            writer.write(piece)
            await writer.drain()
        reply = await asyncio.wait_for(reader.read(), 5)
        writer.close()
    assert b" 202 " in reply.split(b"\r\n")[0]


def test_gate_repr_hides_the_secret():
    assert "s3cret-value" not in repr(hooks.Gate({}, "s3cret-value", None, {}))


async def test_calendar_route_answers_before_sync(monkeypatch):
    """The push is answered 200 with no Google call; the trigger is only woken for its sync."""
    row = {
        "id": str(uuid.uuid4()),
        "agent_id": "a1",
        "kind": "calendar",
        "enabled": True,
        "spec": {"account": "a@example.com", "calendar": "primary"},
        "cursor": {"channel_id": "c1", "token_sha256": hashlib.sha256(b"tok").hexdigest()},
    }
    woken = []

    async def wake(db, ids, api_for=None):
        woken.extend(ids)

    monkeypatch.setattr(calendar, "wake", wake)
    heads = {"X-Goog-Channel-ID": "c1", "X-Goog-Channel-Token": "tok", "X-Goog-Resource-State": "exists"}
    async with listening(hooks.route(FakeDb([row]))) as server:
        assert await post(server, "/hooks/calendar", heads) == 200
    assert woken == [row["id"]]
