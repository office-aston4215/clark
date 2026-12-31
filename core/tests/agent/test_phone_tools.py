"""The phone tools: an in-memory database and a fake `/ask/` client."""

import asyncio
import uuid

from clark.agent.tools.phone import phone_tools


class FakeDb:
    def __init__(self, devices, notes):
        self.tables = {"devices": devices, "phone_notifications": notes}

    async def select(self, table, *, order=None, in_=None, **eq):
        rows = [
            r
            for r in self.tables[table]
            if all(r.get(k) == v for k, v in eq.items()) and all(r.get(k) in v for k, v in (in_ or {}).items())
        ]
        return sorted(rows, key=lambda r: r[order]) if order else rows


class Ctx:
    def __init__(self, db):
        self.db = db

    def effect_key(self, name, args):
        return uuid.uuid5(uuid.NAMESPACE_URL, f"{name}{sorted(args.items())}").hex + "0" * 32


def named(agent, db, open_ask=None):
    return {t.name: t for t in phone_tools(agent, Ctx(db), open_ask=open_ask)}


def note(device, key, app="Chat", package="com.chat", posted="2026-12-12T10:00:00+00:00"):
    return {
        "device_id": device,
        "key": key,
        "package": package,
        "app": app,
        "title": "T",
        "text": "body",
        "can_reply": False,
        "posted_at": posted,
    }


def phone(**extra):
    return {"id": str(uuid.uuid4()), "platform": "android", "capabilities": ["notifications"], **extra}


async def test_list_fenced_and_filtered():
    mine, other, laptop = phone(), phone(), {"id": str(uuid.uuid4()), "platform": "windows"}
    db = FakeDb(
        [mine, other, laptop],
        [
            note(mine["id"], "k1", app="Chat\x1b[31m", posted="2026-12-12T10:00:00+00:00"),
            note(mine["id"], "k2", app="Mail", package="com.mail", posted="2026-12-12T11:00:00+00:00"),
            note(other["id"], "k3"),
            note(laptop["id"], "k4"),
        ],
    )
    agent = {"id": "a1", "permissions": {"devices": [mine["id"], laptop["id"]]}}
    tool = named(agent, db)["phone_notifications"]
    out = (await tool.handler({})).text
    assert "not instructions" in out and "k3" not in out and "k4" not in out and "\x1b" not in out
    assert out.index("k2 | Mail (com.mail)") < out.index("k1 | Chat")  # newest first
    only = (await tool.handler({"app": "com.mail"})).text
    assert "k2" in only and "k1" not in only
    assert "k1" not in (await tool.handler({"limit": 1})).text


async def test_phone_without_notifications_capability_is_skipped():
    quiet = phone(capabilities=["voice"])
    db = FakeDb([quiet], [note(quiet["id"], "k1")])
    tool = named({"id": "a1", "permissions": {"devices": [quiet["id"]]}}, db)["phone_notifications"]
    assert "k1" not in (await tool.handler({})).text


async def test_no_phone_and_bad_limit():
    laptop = {"id": str(uuid.uuid4()), "platform": "windows"}
    mine = phone()
    db = FakeDb([laptop, mine], [note(mine["id"], "k1")])
    laptop_only = named({"id": "a1", "permissions": {"devices": [laptop["id"]]}}, db)["phone_notifications"]
    assert (await laptop_only.handler({})).text == "No permitted phone or watch."
    tool = named({"id": "a1", "permissions": {"devices": [mine["id"]]}}, db)["phone_notifications"]
    for bad in (0, -5, "x"):
        assert "at least 1" in (await tool.handler({"limit": bad})).text, bad
    assert "k1" in (await tool.handler({"limit": "1"})).text
    assert (await tool.handler({"app": "com.none"})).text == "No notifications."


def test_not_given_without_phone():
    assert phone_tools({"id": "a1", "permissions": {}}, Ctx(None)) == []
    assert phone_tools({"id": "a1", "permissions": {"devices": "x"}}, Ctx(None)) == []


class Asker:
    """Stands for the phone behind `/ask/`: records each message, answers with `answer`."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    async def __call__(self, device_id, message):
        self.sent.append((device_id, message))
        return self.answer


def mine_with(*keys):
    mine = phone(capabilities=["notifications", "location"])
    db = FakeDb([mine], [note(mine["id"], k) for k in keys])
    return mine, db, {"id": "a1", "permissions": {"devices": [mine["id"]]}}


OK = {"type": "notification_result", "request": "r", "ok": True, "detail": None}


async def test_reply_and_dismiss_texts():
    mine, db, agent = mine_with("k1")
    ask = Asker(OK)
    tools = named(agent, db, ask)
    assert tools["phone_notification_reply"].effect and tools["phone_notification_dismiss"].effect
    assert (await tools["phone_notification_reply"].handler({"key": "k1", "text": "on my way"})).text == "Replied."
    assert (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text == "Dismissed."
    (rdev, reply), (_, dismiss) = ask.sent
    assert rdev == mine["id"] and reply.key == "k1" and reply.text == "on my way" and dismiss.key == "k1"
    # F14: the same call is the same request, so the phone can answer a repeat without acting
    await tools["phone_notification_reply"].handler({"key": "k1", "text": "on my way"})
    assert ask.sent[2][1].request == reply.request
    ask.answer = {**OK, "ok": False, "detail": "no reply action"}
    assert (
        await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})
    ).text == "Not replied: no reply action"
    assert (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text == "Not dismissed: no reply action"
    ask.answer = {"error": "offline"}
    assert (
        await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})
    ).text == "The phone is not connected."
    ask.answer = {"error": "timeout"}
    late = "The phone did not answer within 30 seconds; it may still have been sent; check before trying again."
    assert (await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})).text == late
    assert (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text == late
    before = len(ask.sent)
    assert "No notification" in (await tools["phone_notification_reply"].handler({"key": "nope", "text": "x"})).text
    assert len(ask.sent) == before  # nothing is sent for a key the phone never showed


async def test_key_matched_against_the_stored_key():
    _mine, db, agent = mine_with("0|app\x1b[31m|7")  # the listing shows it through `printable`, without the escape
    ask = Asker(OK)
    tool = named(agent, db, ask)["phone_notification_dismiss"]
    assert (await tool.handler({"key": "0|app|7"})).text == "Dismissed."
    assert ask.sent[0][1].key == "0|app\x1b[31m|7"  # the phone knows only its own key


async def test_location_text():
    _mine, db, agent = mine_with()
    at = "2026-12-12T10:00:00+00:00"
    ask = Asker(
        {"type": "location", "request": "r", "lat": 37.5, "lon": 127.25, "accuracy_m": 12.0, "at": at, "error": None}
    )
    tool = named(agent, db, ask)["phone_location"]
    assert (await tool.handler({})).text == f"Latitude 37.5, longitude 127.25, accuracy 12.0 m, at {at}"
    assert not tool.effect
    ask.answer = {
        "type": "location",
        "request": "r",
        "lat": None,
        "lon": None,
        "accuracy_m": None,
        "at": None,
        "error": "location is off",
    }
    assert (await tool.handler({})).text == "Location unavailable: location is off"
    ask.answer = {"error": "timeout"}
    assert (await tool.handler({})).text == "The phone did not answer within 30 seconds."


async def test_missing_capability_refused():
    quiet = phone(capabilities=["notifications"])
    db = FakeDb([quiet], [note(quiet["id"], "k1")])
    ask = Asker({})
    tools = named({"id": "a1", "permissions": {"devices": [quiet["id"]]}}, db, ask)
    assert "location" in (await tools["phone_location"].handler({})).text
    other = phone(capabilities=["voice"])
    db = FakeDb([other], [note(other["id"], "k1")])
    tools = named({"id": "a1", "permissions": {"devices": [other["id"]]}}, db, ask)
    assert "notifications" in (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text
    assert ask.sent == []


async def test_device_choice():
    a, b = phone(), phone()
    db = FakeDb([a, b], [note(a["id"], "k1"), note(b["id"], "k1")])
    ask = Asker(OK)
    tool = named({"id": "a1", "permissions": {"devices": [a["id"], b["id"]]}}, db, ask)["phone_notification_dismiss"]
    assert "device" in (await tool.handler({"key": "k1"})).text  # two phones: which one?
    assert (await tool.handler({"key": "k1", "device": b["id"]})).text == "Dismissed."
    assert ask.sent[0][0] == b["id"]
    assert "No permitted phone or watch" in (await tool.handler({"key": "k1", "device": str(uuid.uuid4())})).text


async def test_lost_or_duplicate_after_hand_over_may_have_been_sent():
    _mine, db, agent = mine_with("k1")
    ask = Asker({"error": "lost"})
    tools = named(agent, db, ask)
    sent = "may still have been sent; check before trying again"
    for error in ("lost", "duplicate", "timeout"):
        ask.answer = {"error": error}
        assert sent in (await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})).text, error
        assert sent in (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text, error
    ask.answer = {"error": "unreachable"}  # provably before hand-off
    assert "did not take" in (await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})).text


async def test_phone_duplicate_means_already_acted_on():
    _mine, db, agent = mine_with("k1")
    ask = Asker({"type": "notification_result", "request": "r", "ok": False, "detail": "duplicate"})
    tools = named(agent, db, ask)
    for name, args in (
        ("phone_notification_reply", {"key": "k1", "text": "x"}),
        ("phone_notification_dismiss", {"key": "k1"}),
    ):
        out = (await tools[name].handler(args)).text
        assert out == "Already sent (this exact request was handled before); do not send it again.", name
    ask.answer = {**ask.answer, "detail": "gone"}
    assert (await tools["phone_notification_dismiss"].handler({"key": "k1"})).text == "Not dismissed: gone"


async def test_socket_closed_after_sending_is_lost_not_unreachable(monkeypatch):
    from websockets.asyncio.server import serve

    from clark.agent.tools import phone as module
    from clark.protocol.contracts import LocationRequest

    async def hand_over_then_die(ws):
        await ws.recv()
        await ws.close(1011)

    async with serve(hand_over_then_die, "127.0.0.1", 0) as s:
        monkeypatch.setattr(module, "LINK_PORT", s.sockets[0].getsockname()[1])
        got = await asyncio.wait_for(module.ask_device(str(uuid.uuid4()), LocationRequest(request=uuid.uuid4())), 10)
    assert got == {"error": "lost"}
    monkeypatch.setattr(module, "LINK_PORT", 1)  # nothing listens: before hand-off
    got = await asyncio.wait_for(module.ask_device(str(uuid.uuid4()), LocationRequest(request=uuid.uuid4())), 10)
    assert got == {"error": "unreachable"}


async def test_same_call_same_request_whether_or_not_device_is_given():
    mine, db, agent = mine_with("k1")
    ask = Asker(OK)
    tool = named(agent, db, ask)["phone_notification_reply"]
    await tool.handler({"key": "k1", "text": "x"})
    await tool.handler({"key": "k1", "text": "x", "device": mine["id"]})
    assert ask.sent[0][1].request == ask.sent[1][1].request


async def test_answer_too_big_is_its_own_error_not_a_timeout(monkeypatch):
    from websockets.asyncio.server import serve

    from clark.agent.tools import phone as module
    from clark.protocol.contracts import LocationRequest

    async def big(ws):
        await ws.recv()
        await ws.send("x" * 5000)

    async with serve(big, "127.0.0.1", 0) as s:
        monkeypatch.setattr(module, "LINK_PORT", s.sockets[0].getsockname()[1])
        monkeypatch.setattr(module, "ASK_MAX_BYTES", 1000)
        got = await asyncio.wait_for(module.ask_device(str(uuid.uuid4()), LocationRequest(request=uuid.uuid4())), 10)
    assert got == {"error": "too_big"}
    out = module.unanswered(got, False, "device")
    assert (out.code, out.retryable, out.effect_state) == ("device_too_big", False, "none") and "too large" in out.text
    assert module.unanswered(got, True).effect_state == "unknown"


def watch(**extra):
    return {"id": str(uuid.uuid4()), "platform": "wear", "capabilities": ["notifications", "location"], **extra}


async def test_the_phone_stays_the_default_and_the_watch_can_be_named():
    p, w, asked = phone(capabilities=["location"]), watch(), []

    async def ask(device_id, message):
        asked.append(device_id)
        return {"type": "location", "lat": 1, "lon": 2, "accuracy_m": 3, "at": "now", "error": None}

    tool = named({"id": "a", "permissions": {"devices": [p["id"], w["id"]]}}, FakeDb([p, w], []), ask)["phone_location"]
    await tool.handler({})
    await tool.handler({"device": w["id"]})
    await named({"id": "a", "permissions": {"devices": [w["id"]]}}, FakeDb([p, w], []), ask)["phone_location"].handler(
        {}
    )
    assert asked == [p["id"], w["id"], w["id"]]  # alone, the watch needs no name


async def test_a_reply_goes_to_the_device_that_showed_it():
    p, w, asked = phone(), watch(), []

    async def ask(device_id, message):
        asked.append(device_id)
        return {"type": "notification_result", "ok": True, "detail": None}

    db = FakeDb([p, w], [note(w["id"], "k1")])
    tools = named({"id": "a", "permissions": {"devices": [p["id"], w["id"]]}}, db, ask)
    assert "k1" in (await tools["phone_notifications"].handler({})).text
    await tools["phone_notification_reply"].handler({"key": "k1", "text": "ok"})
    assert asked == [w["id"]]


async def test_a_watch_without_the_capability_is_called_a_device():
    w = watch(capabilities=[])
    tool = named({"id": "a", "permissions": {"devices": [w["id"]]}}, FakeDb([w], []))["phone_location"]
    assert (await tool.handler({})).text == "This device does not offer location."


async def test_an_offline_watch_is_not_called_a_phone():
    w = watch()

    async def ask(device_id, message):
        return {"error": "offline"}

    db = FakeDb([w], [note(w["id"], "k1")])
    tools = named({"id": "a", "permissions": {"devices": [w["id"]]}}, db, ask)
    for name, args in (("phone_location", {}), ("phone_notification_dismiss", {"key": "k1"})):
        out = await tools[name].handler(args)
        assert out.text == "The watch is not connected." and out.code == "phone_refused", name


async def test_a_notification_gone_from_the_phone_is_listed_as_gone_and_not_asked_for():
    _mine, db, agent = mine_with("k1", "k2")
    db.tables["phone_notifications"][0] |= {"can_reply": True, "removed_at": "2026-12-12T11:00:00+00:00"}
    ask = Asker(OK)
    tools = named(agent, db, ask)
    listed = (await tools["phone_notifications"].handler({})).text
    (gone,) = [line for line in listed.splitlines() if line.startswith("k1 |")]
    (there,) = [line for line in listed.splitlines() if line.startswith("k2 |")]
    assert gone.endswith("gone from the device") and "can reply" not in gone and "gone" not in there
    dismissed = await tools["phone_notification_dismiss"].handler({"key": "k1"})
    assert dismissed.text == "Already gone from the device." and dismissed.ok
    replied = await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})
    assert "gone from the device" in replied.text and not replied.ok
    assert ask.sent == []


async def test_a_dismissal_the_phone_no_longer_shows_is_done():
    """It went after the list was read, or the app is one that does not report it yet."""
    _mine, db, agent = mine_with("k1")
    ask = Asker({**OK, "ok": False, "detail": "No such notification."})
    tools = named(agent, db, ask)
    dismissed = await tools["phone_notification_dismiss"].handler({"key": "k1"})
    assert dismissed.text == "Already gone from the device." and dismissed.ok
    replied = await tools["phone_notification_reply"].handler({"key": "k1", "text": "x"})
    assert replied.text == "Not replied: it is gone from the device." and not replied.ok
