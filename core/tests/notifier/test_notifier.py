"""The notifier against the real tables (marker db): the shared notify_state row and the test's own
devices are put back at the end; its messages too."""

import uuid

import pytest

from clark.common.testing import made_since
from clark.kernel import google
from clark.kernel.status import UP_SECONDS
from clark.notifier import fcm
from clark.notifier import state as notifier_main
from clark.notifier.state import Notifier
from clark.protocol.contracts import Notify, NotifyState

pytestmark = pytest.mark.db
PUSH_KEYS = {
    "version",
    "reports",
    "reports_through",
    "high",
    "critical_id",
    "core_down",
    "approvals",
    "stop",
    "call_id",
    "call_state",
}


@pytest.fixture
async def notifier(db, monkeypatch):
    state = (await db.select("notify_state", id=1))[0]
    sent, failing = [], {}
    since = await made_since(db)

    async def send(token, data, priority):
        sent.append((token, data, priority))
        if token in failing:
            raise failing[token]

    n = Notifier(db)

    async def target():  # the shared `fcm` setting is never written by a test
        return send

    monkeypatch.setattr(n, "fcm_target", target)
    n.sent, n.failing = sent, failing
    n.device_ids = []
    yield n
    for m in await db.select("messages", gt={"created_at": since}):  # the test's own, the pass's report included
        await db.delete("message_content", id=m["id"])
    for id_ in n.device_ids:
        await db.delete("devices", id=id_)
    await db.update("notify_state", {"state": state["state"], "changed_at": state["changed_at"]}, id=1)


async def add_device(db, n, token, platform="android"):
    row = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "t", "platform": platform, "fcm_token": token})
    n.device_ids.append(row["id"])
    return row


async def to_owner(db, label, body="r", **extra):
    core = await db.core()
    return await db.insert(
        "messages", {"from_agent": core["id"], "to_agent": None, "label": label, "body": body, **extra}
    )


async def test_counts_only_finished_reports(db, notifier):
    before = (await notifier.compute())["reports"]["count"]
    done = await to_owner(db, "report")
    await to_owner(db, "report", streaming=True)
    await to_owner(db, "conversation")
    state = await notifier.compute()
    assert state["reports"]["count"] == before + 1
    assert state["reports"]["through"] == done["created_at"]


async def test_critical_rows_drawn(db, notifier):
    mid = await to_owner(db, "critical", "fire")
    assert (await notifier.compute())["critical"][-1] == {
        "id": mid["id"],
        "body": "fire",
        "created_at": mid["created_at"],
    }


async def test_unheard_conversation_counts(db, notifier):
    before = (await notifier.compute())["reports"]["count"]
    span = await to_owner(db, "conversation", unheard=True)
    await to_owner(db, "conversation", unheard=True, streaming=True)  # unfinished: not yet
    state = (await notifier.compute())["reports"]
    assert state["count"] == before + 1 and state["through"] == span["created_at"]


async def test_version_bumps_only_on_change(db, notifier):
    await notifier.run_once()
    first = (await db.select("notify_state", id=1))[0]["state"]
    await notifier.run_once()
    assert (await db.select("notify_state", id=1))[0]["state"] == first
    await to_owner(db, "report")
    await notifier.run_once()
    assert (await db.select("notify_state", id=1))[0]["state"]["version"] == first["version"] + 1


async def test_core_is_down_only_after_a_minute_of_watching(db, notifier):
    core = await db.core()
    beat = {"kind": "process", "id": f"agent:{core['slug']}"}
    before = await db.select("heartbeats", **beat)
    try:
        await db.delete("heartbeats", **beat)
        assert (await notifier.compute())["core_down"] is False  # a start, or the PC woke: Core has not beaten yet
        notifier.down_since -= UP_SECONDS
        assert (await notifier.compute())["core_down"] is True
        await db.upsert("heartbeats", {**beat, "at": "now"})
        assert (await notifier.compute())["core_down"] is False and notifier.down_since is None
    finally:
        if before:
            await db.upsert("heartbeats", before[0])
        else:
            await db.delete("heartbeats", **beat)


async def test_unregistered_clears_token(db, notifier):
    token = f"tok-{uuid.uuid4().hex}"
    device = await add_device(db, notifier, token)
    notifier.failing[token] = fcm.Unregistered("UNREGISTERED", 404)
    await to_owner(db, "report")
    await notifier.run_once()
    assert (await db.select("devices", id=device["id"]))[0]["fcm_token"] is None
    assert notifier.report.reported is False


async def test_push_data_and_new_token(db, notifier):
    token = f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, token)
    await add_device(db, notifier, None)  # no token: skipped
    wrist = f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, wrist, "wear")  # the watch rings from its own push
    await to_owner(db, "report")
    await notifier.run_once()
    ours = [d for t, d, _ in notifier.sent if t == token]
    assert len(ours) == 1 and set(ours[0]) == PUSH_KEYS
    assert [d for t, d, _ in notifier.sent if t == wrist] == ours
    assert all(isinstance(v, str) for v in ours[0].values())
    await notifier.run_once()  # unchanged and already pushed: nothing more
    assert len([1 for t, *_ in notifier.sent if t == token]) == 1


async def test_row_socket_and_push_carry_one_form_of_each_instant(db, notifier):
    """The database writes `+00:00`, the contract `Z`: the stored state, device-link's `notify` (the contract) and the
    push must carry the same text, or the phone takes one version for two."""
    token = f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, token)
    await to_owner(db, "report")
    await to_owner(db, "critical", "fire")
    await notifier.run_once()
    stored = (await db.select("notify_state", id=1))[0]["state"]
    sent = Notify(state=stored).model_dump(mode="json")["state"]
    assert stored == sent
    pushed = [d for t, d, _ in notifier.sent if t == token][-1]
    assert pushed["reports_through"] == sent["reports"]["through"]


async def test_fcm_failures(db, notifier):
    token = f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, token)
    # not the live pile's text
    notifier.failing[token] = google.GoogleError(f"PERMISSION_DENIED-{uuid.uuid4().hex}", 403)
    core = await db.core()
    since = await made_since(db)
    await to_owner(db, "report")
    await notifier.run_once()
    await notifier.run_once()
    errors = [
        m
        for m in await db.select("messages", gt={"created_at": since}, kind="error", to_agent=core["id"])
        if m["from_agent"] == core["id"]
    ]
    assert len(errors) == 1 and "PERMISSION_DENIED" in errors[0]["body"]
    assert (await db.select("notify_state", id=1))[0]["state"]["reports"]["count"] >= 1


async def test_one_report_for_two_failing_devices_and_retry(db, notifier):
    a, b = f"tok-{uuid.uuid4().hex}", f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, a)
    await add_device(db, notifier, b)
    core = await db.core()
    since = await made_since(db)

    async def reports():
        return [
            m
            for m in await db.select("messages", gt={"created_at": since}, kind="error", to_agent=core["id"])
            if m["from_agent"] == core["id"]
        ]

    await to_owner(db, "report")
    await notifier.run_once()  # both get the first state
    assert len([1 for t, *_ in notifier.sent if t in (a, b)]) == 2 and not await reports()
    notifier.failing[a] = notifier.failing[b] = google.GoogleError(f"PERMISSION_DENIED-{uuid.uuid4().hex}", 403)
    await to_owner(db, "report")
    await notifier.run_once()  # the newer state fails on both: one report
    assert len(await reports()) == 1
    del notifier.failing[a]
    notifier.sent.clear()
    await notifier.run_once()  # unchanged state: both failed pushes are tried again, b still fails
    assert {t for t, *_ in notifier.sent} == {a, b}
    assert len(await reports()) == 1  # still the same run of failures
    del notifier.failing[b]
    await notifier.run_once()
    assert notifier.report.reported is False


async def _done(value):
    return value


def test_streaming_updates_do_not_wake():
    assert not notifier_main.wakes({"data": {"type": "UPDATE", "record": {"streaming": True}}})
    assert notifier_main.wakes({"data": {"type": "UPDATE", "record": {"streaming": False}}})
    assert notifier_main.wakes({"data": {"type": "INSERT", "record": {"streaming": True}}}) is False
    assert notifier_main.wakes({"data": {"type": "DELETE"}})  # no record: wake
    assert notifier_main.wakes({"data": {"type": "UPDATE", "record": None}})  # dropped by Realtime: wake
    assert notifier_main.wakes({})  # unknown shape: wake


def test_alerting():
    def s(r, c, e, high=0, approvals=(), stop=False):
        return {
            "reports": {"count": r, "high": high},
            "core_down": bool(c),
            "stop": stop,
            "critical": [{"id": i} for i in e],
            "approvals": list(approvals),
        }

    assert notifier_main.alerting(None, s(1, 0, [], high=1))
    assert not notifier_main.alerting(None, s(1, 0, []))  # a normal report alone is not high priority
    assert not notifier_main.alerting(s(2, 0, []), s(1, 0, []))  # a read: shows nothing new
    assert not notifier_main.alerting(s(1, 0, []), s(2, 0, []))  # more normal reports alone
    assert notifier_main.alerting(s(1, 0, [], high=1), s(2, 0, [], high=2))
    assert notifier_main.alerting(s(1, 0, ["a"]), s(1, 0, ["a", "b"]))
    assert not notifier_main.alerting(s(1, 0, ["a"]), s(1, 0, ["a"]))
    assert notifier_main.alerting(s(0, 0, []), s(0, 0, [], approvals=["x"]))
    assert notifier_main.alerting(s(0, 0, []), s(0, 1, []))
    assert notifier_main.alerting(s(0, 0, []), s(0, 0, [], stop=True))
    assert not notifier_main.alerting(s(0, 0, [], stop=True), s(0, 0, []))  # the stop turning off


def test_push_data_counts_only():
    state = {
        "version": 3,
        "reports": {"count": 1, "high": 1, "through": "t"},
        "stop": True,
        "approvals": [{"summary": "APPROVAL-TEXT"}],
        "critical": [{"id": "e1", "body": "FIRE-TEXT", "created_at": "t"}],
        "core_down": True,
        "call": None,
    }
    data = notifier_main.push_data(state)
    assert set(data) == PUSH_KEYS and all(isinstance(v, str) for v in data.values())
    assert not any(t in v for v in data.values() for t in ("FIRE-TEXT", "APPROVAL-TEXT"))
    assert (data["stop"], data["approvals"], data["high"], data["critical_id"]) == ("1", "1", "1", "e1") and data[
        "core_down"
    ] == "1"


async def test_push_only_when_its_data_changed(db, notifier, monkeypatch):
    await add_device(db, notifier, "tok-1")
    base = await notifier.compute()
    monkeypatch.setattr(notifier, "compute", lambda: _done(base))  # no shared setting is written (D-AW)
    await notifier.run_once()
    n = len(notifier.sent)
    assert n >= 1
    monkeypatch.setattr(notifier, "compute", lambda: _done({**base, "home": {"lat": 1, "lon": 2, "radius_m": 3}}))
    await notifier.run_once()  # the row's state changes (home), the push data does not
    assert len(notifier.sent) == n


async def test_priority_follows_what_the_push_shows(db, notifier):
    await add_device(db, notifier, "tok-1")
    r = await to_owner(db, "report", priority="high")
    await notifier.run_once()
    assert notifier.sent[-1][2] == "high"
    await db.update("message_delivery", {"read_at": "now"}, message_id=r["id"])
    await notifier.run_once()
    assert notifier.sent[-1][2] == "normal"


async def test_normal_report_push_is_normal_priority(db, notifier):
    await add_device(db, notifier, "tok-1")
    await notifier.run_once()  # the device shows the current state
    await to_owner(db, "report")
    await notifier.run_once()
    assert notifier.sent[-1][2] == "normal"


async def test_high_report_push_is_high(db, notifier):
    await add_device(db, notifier, "tok-1")
    await notifier.run_once()
    await to_owner(db, "report", priority="high")
    await notifier.run_once()
    assert notifier.sent[-1][2] == "high"


async def test_priority_is_per_device(db, notifier):
    """A device whose push failed has not shown the new emergency, even when another device's push succeeded."""
    a, b = f"tok-{uuid.uuid4().hex}", f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, a)
    await add_device(db, notifier, b)
    await notifier.run_once()  # both show the current state
    notifier.failing[b] = google.GoogleError("UNAVAILABLE", 503)
    await to_owner(db, "critical", "fire")
    await notifier.run_once()  # a shows it, b fails
    del notifier.failing[b]
    notifier.sent.clear()
    await notifier.run_once()  # only b is tried again
    assert [(t, p) for t, _, p in notifier.sent] == [(b, "high")]


async def test_state_has_high_stop_and_approvals(db, notifier):
    before = await notifier.compute()
    places = await db.setting("notify.places")
    office = {"name": "t-place-office", "lat": 37.5, "lon": 127.0, "radius_m": 120}
    await to_owner(db, "report", priority="high")
    await to_owner(db, "report")
    slug = f"t-nt-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    try:
        task = await db.insert("tasks", {"agent_id": agent["id"], "title": "t"})
        await db.insert(
            "approvals",
            {
                "agent_id": agent["id"],
                "task_id": task["id"],
                "tool": "bash",
                "args": {},
                "summary": "bash:\x1b[31m ls\nnow",
            },
        )
        await db.update("system_state", {"emergency_stop": True}, id=1)
        await db.rpc("setting_set", p_key="notify.places", p_value=[office])
        state = await notifier.compute()
        assert state["reports"]["high"] == before["reports"]["high"] + 1
        assert state["reports"]["count"] == before["reports"]["count"] + 2
        assert (before["stop"], state["stop"]) == (False, True)
        mine = [a for a in state["approvals"] if a["agent"] == slug]
        assert len(mine) == 1 and mine[0]["summary"] == "bash: ls now"
        assert state["places"] == [office]
    finally:
        await db.rpc("setting_set", p_key="notify.places", p_value=places)
        await db.update("system_state", {"emergency_stop": before["stop"]}, id=1)
        await db.delete("agents", id=agent["id"])
    NotifyState.model_validate({**state, "version": 1})


def test_devices_wake_only_for_fields_the_notifier_reads():
    wake = notifier_main.devices_wake()

    def change(**fields):
        return {
            "data": {
                "type": "UPDATE",
                "record": {
                    "id": "d1",
                    "connected_at": None,
                    "disconnected_at": None,
                    "earphones": False,
                    "at_home": False,
                    "fcm_token": "t",
                    "platform": "android",
                    "foreground_app": "a",
                    **fields,
                },
            }
        }

    assert wake(change())  # the first sight of a device
    assert not wake(change(foreground_app="b", battery=5, last_input_at="x", network="wifi"))
    assert wake(change(earphones=True))
    assert wake(change(fcm_token="u"))
    assert wake(change(worn=True))  # a watch put on moves where the owner is
    assert wake({"data": {"type": "DELETE"}})


async def test_push_data_carries_call_without_text(db, notifier):
    live = {"state": ["ringing", "waiting", "connected"]}
    assert not await db.select("calls", in_=live), "a call is live on this stack"
    assert not await db.select("conversations", is_null=("closed_at",)), "a conversation is open on this stack"
    token = f"tok-{uuid.uuid4().hex}"
    await add_device(db, notifier, token)
    await notifier.run_once()  # the device shows the current state
    call_id = await db.rpc("call_start", p_reason="CALL-REASON-TEXT")
    try:
        state = await notifier.compute()
        assert state["call"]["id"] == call_id and state["call"]["state"] == "ringing"
        assert state["call"]["device_id"] is None and state["call"]["ring_until"]
        await notifier.run_once()
        token_, data, priority = notifier.sent[-1]
        assert (token_, priority) == (token, "high")
        assert set(data) == PUSH_KEYS and (data["call_id"], data["call_state"]) == (call_id, "ringing")
        assert not any("CALL-REASON-TEXT" in v for v in data.values())
        stored = (await db.select("notify_state", id=1))[0]["state"]
        assert stored["call"]["id"] == call_id
        # rung out: missed, and it says so; answered and dropped: it rings again and nobody missed it
        await db.update("calls", {"state": "waiting"}, id=call_id)
        assert (await notifier.compute())["call"]["state"] == "waiting"
        await db.update("calls", {"state": "connected"}, id=call_id)
        await db.rpc("call_drop", p_call=call_id)
        assert (await notifier.compute())["call"] is None
    finally:
        await db.delete("calls", id=call_id)
    await notifier.run_once()
    assert (notifier.sent[-1][1]["call_id"], notifier.sent[-1][1]["call_state"]) == ("", "")


def test_new_ringing_call_alerts():
    def s(call=None):
        return {
            "reports": {"count": 0, "high": 0},
            "core_down": False,
            "stop": False,
            "critical": [],
            "approvals": [],
            "call": call,
        }

    def call(id_, state):
        return {"id": id_, "state": state, "ring_until": "t", "device_id": None}

    assert notifier_main.alerting(None, s(call("a", "ringing")))
    assert notifier_main.alerting(s(), s(call("a", "ringing")))
    assert not notifier_main.alerting(s(call("a", "ringing")), s(call("a", "ringing")))  # already shown
    assert notifier_main.alerting(s(call("a", "waiting")), s(call("a", "ringing")))  # the redial wakes the phone too
    assert notifier_main.alerting(s(call("a", "ringing")), s(call("b", "ringing")))
    assert not notifier_main.alerting(s(call("a", "ringing")), s(call("a", "waiting")))
    assert not notifier_main.alerting(s(), s(call("a", "connected")))
    assert not notifier_main.alerting(s(call("a", "ringing")), s())
