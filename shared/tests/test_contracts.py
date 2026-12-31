import json
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from clark.protocol import contracts

COMMITTED = Path(__file__).resolve().parents[2] / "contracts" / "device"
ID = "00000000-0000-4000-8000-000000000001"
AT = "2026-12-24T08:30:00Z"


def test_committed_files_match_the_models():
    """Fails when a model changed without `contracts.export(Path("contracts/device"))` being run and committed."""
    expected = contracts.files()
    found = {
        p.relative_to(COMMITTED).as_posix(): p.read_text(encoding="utf-8")
        for p in COMMITTED.rglob("*.json")
        if not p.name.endswith("_cases.json")  # hand-written vectors, read by their tests
    }
    assert found == expected


def test_samples_parse_and_unknown_fields_break_the_contract():
    for sample in contracts.SAMPLES:
        device_types = ("hello", "auth", "state", "fcm")
        up = (
            sample.type in device_types or sample.type in contracts.voice_types or sample.type in contracts.queued_types
        )
        adapter = contracts.from_device if up or sample.type in CONTROL_UP else contracts.from_link
        assert adapter.validate_json(sample.model_dump_json()) == sample
    with pytest.raises(ValidationError):
        contracts.from_device.validate_json('{"type": "fcm", "token": "t", "extra": 1}')
    with pytest.raises(ValidationError):
        contracts.from_device.validate_json('{"type": "welcome", "device_id": "00000000-0000-4000-8000-000000000001"}')


def test_hello_requires_a_protocol():
    sample = json.loads(contracts.SAMPLES[0].model_dump_json())
    del sample["protocol"]
    with pytest.raises(ValidationError):
        contracts.from_device.validate_json(json.dumps(sample))


CONTROL_UP = ("control_ready", "observation", "act_result", "control_ended", "looked")
CONTROL_DOWN = ("control_start", "observe", "act", "control_end", "look")


def test_tokens_hidden_in_repr():
    tokens = next(s for s in contracts.SAMPLES if s.type == "tokens")
    assert "<stt token>" not in repr(tokens)


def test_tokens_answer_names_its_positions():
    """An answer to `tokens_wanted` names what it answers; without `answers` it is a full round."""
    answer = contracts.from_link.validate_json(
        '{"type": "tokens", "stt": [null], "tts": [], "answers": {"stt": [0], "tts": []}}'
    )
    assert answer.answers == contracts.Positions(stt=[0], tts=[])
    assert contracts.from_link.validate_json('{"type": "tokens", "stt": [], "tts": []}').answers is None


def test_audio_frame_round_trip():
    pcm = bytes(range(256)) * 2 + bytes(128)
    assert len(pcm) == 640
    data = contracts.BinaryFrame.pack(2, 7, pcm)
    kind, seq, body = contracts.BinaryFrame.unpack(data)
    assert (kind, seq, bytes(body)) == (2, 7, pcm)
    with pytest.raises(ValueError):
        contracts.BinaryFrame.unpack(b"\x01\x00")
    with pytest.raises(ValueError):
        contracts.BinaryFrame.pack(4, 0, b"")
    for seq in (-1, 2**32):
        with pytest.raises(ValueError):
            contracts.BinaryFrame.pack(1, seq, b"")
    with pytest.raises(ValueError):
        contracts.BinaryFrame.unpack(b"\x04\x00\x00\x00\x00")


def test_unknown_voice_field_refused():
    with pytest.raises(ValidationError):
        contracts.from_device.validate_json(f'{{"type": "cut_in", "conversation_id": "{contracts._ID}", "x": 1}}')
    with pytest.raises(ValidationError):
        contracts.from_link.validate_json('{"type": "stop", "x": 1}')


def test_control_samples_match_schema(tmp_path):
    contracts.export(tmp_path)
    control = [s for s in contracts.SAMPLES if s.type in CONTROL_UP + CONTROL_DOWN]
    assert len(control) == 10
    assert contracts.control_types == {s.type for s in control}
    for sample in control:
        text = (tmp_path / "samples" / f"{sample.type}.json").read_text(encoding="utf-8")
        adapter = contracts.from_device if sample.type in CONTROL_UP else contracts.from_link
        assert adapter.validate_json(text) == sample


def test_typed_value_hidden_in_repr():
    act = next(s for s in contracts.SAMPLES if s.type == "act")
    typed = act.actions[1].typed
    assert typed.value not in repr(typed) and typed.value not in repr(act)
    assert "not a secret" in typed.value  # samples hold an obvious placeholder, never a realistic secret


def test_password_node_value_refused():
    node = {
        "i": 1,
        "parent": 0,
        "role": "edit",
        "name": "Password",
        "value": "hunter2",
        "states": ["password"],
        "rect": (0, 0, 1, 1),
        "rid": None,
        "actions": [],
    }
    with pytest.raises(ValidationError):
        contracts.Node(**node)
    contracts.Node(**{**node, "value": None})


def test_action_new_ops_round_trip():
    for op in (
        "focus",
        "minimize",
        "maximize",
        "restore",
        "close",
        "move",
        "resize",
        "open_link",
        "wait_text",
        "long_press",
    ):
        a = contracts.Action(op=op, url="https://example.com", seconds=1.5, width=300, height=200)
        assert contracts.Action.model_validate_json(a.model_dump_json()) == a
    with pytest.raises(ValidationError):
        contracts.Action(op="wait_text", seconds=0)


def test_typed_requires_part():
    with pytest.raises(ValidationError):
        contracts.Typed(value="x", apps=[], sites=[])
    with pytest.raises(ValidationError):
        contracts.Typed(value="x", apps=[], sites=[], part="pin")
    for part in ("user", "password", "totp"):
        contracts.Typed(value="x", apps=[], sites=[], part=part)


def test_observe_monitor_all():
    assert contracts.Observe(seq=1, screenshot=True).monitor is None
    for m in ("all", 0, 2):
        assert contracts.Observe(seq=1, screenshot=True, monitor=m).monitor == m
        assert contracts.Action(op="look", monitor=m).monitor == m
    with pytest.raises(ValidationError):
        contracts.Observe(seq=1, screenshot=True, monitor="first")
    node = {
        "i": 0,
        "parent": None,
        "role": "window",
        "name": "",
        "value": None,
        "states": [],
        "rect": (0, 0, 1, 1),
        "rid": None,
        "actions": [],
    }
    assert contracts.Node(**node).monitor is None
    assert contracts.Node(**node, monitor=1).monitor == 1


def test_new_stops_and_no_border_outcome():
    snap = contracts.Snapshot(app="a", host=None, nodes=[], screenshot=False, width=1, height=1)
    for stop in ("blocked", "wrong_field"):
        contracts.ActResult(seq=1, done=0, stop=stop, detail=None, observation=snap)
    for outcome in ("no_border", "not_worn", "busy"):
        contracts.ControlReady(session=contracts._ID, outcome=outcome)


def test_samples_cover_the_new_fields():
    act = next(s for s in contracts.SAMPLES if s.type == "act")
    assert any(a.op == "open_link" and a.url for a in act.actions)
    assert any(a.typed and a.typed.part for a in act.actions)
    assert next(s for s in contracts.SAMPLES if s.type == "observe").monitor == "all"
    assert next(s for s in contracts.SAMPLES if s.type == "observation").nodes[0].monitor == 0


def test_call_messages_go_to_voice_and_notify_state_carries_the_call():
    assert {"call_answer", "call_decline", "call_hangup"} <= contracts.voice_types
    notify = next(s for s in contracts.SAMPLES if s.type == "notify")
    assert notify.state.call.state == "ringing"
    assert next(s for s in contracts.SAMPLES if s.type == "talk_start").call_id
    bad = json.loads(notify.model_dump_json())
    bad["state"]["call"]["state"] = "ended"
    with pytest.raises(ValidationError):
        contracts.from_link.validate_json(json.dumps(bad))


def test_an_app_from_before_0_9_0_is_told_to_update_without_a_number():
    assert contracts.outdated_reason(9, "0.9.0") == "update the app"
    assert contracts.outdated_reason("0.8.0", "0.9.0") == "update the app (protocol 0.9.0)"


def test_a_png_frame_round_trips():
    assert contracts.BinaryFrame.unpack(contracts.BinaryFrame.pack(3, 1, b"png"))[0] == 3


def test_every_queued_message_has_seq():
    names = {
        "read_critical",
        "emergency_stop",
        "approval_decide",
        "phone_notification",
        "notifications_shown",
        "notification_result",
        "location",
        "file_result",
        "health",
        "health_result",
    }
    assert contracts.queued_types == names
    for t in contracts.QUEUED.__args__:
        assert t.model_fields["seq"].annotation is int
        sample = next(s for s in contracts.SAMPLES if s.type == t.model_fields["type"].default)
        bad = {**json.loads(sample.model_dump_json()), "seq": 0}
        with pytest.raises(ValidationError):
            contracts.from_device.validate_json(json.dumps(bad))
        del bad["seq"]
        with pytest.raises(ValidationError):
            contracts.from_device.validate_json(json.dumps(bad))


def test_stop_and_emergency_stop_are_distinct_types():
    assert contracts.Stop().type == "stop" and "stop" not in contracts.queued_types
    assert contracts.EmergencyStop(seq=1, set=True, at=contracts._AT).type == "emergency_stop"
    assert contracts.from_link.validate_json('{"type": "stop"}').type == "stop"
    with pytest.raises(ValidationError):
        contracts.from_link.validate_json(
            '{"type": "emergency_stop", "seq": 1, "set": true, "at": "2026-12-09T08:30:00Z"}'
        )


def test_a_link_ack_and_asks_are_link_messages():
    for t in ("ack", "location_request", "notification_reply", "notification_dismiss", "file_request"):
        assert any(s.type == t for s in contracts.SAMPLES)
    assert contracts.ask_types == {
        "location_request",
        "notification_reply",
        "notification_dismiss",
        "file_request",
        "health_measure",
    }
    with pytest.raises(ValidationError):
        contracts.from_device.validate_json(json.dumps({"type": "ack", "seq": 1}))


def test_hello_carries_the_hardware_id_hidden_and_the_queue():
    hello = contracts.SAMPLES[0]
    assert hello.capabilities == ["voice", "control", "notifications", "location"] and hello.queue
    assert "<hardware id>" not in repr(hello)
    with pytest.raises(ValidationError):
        contracts.Hello(token="t", device_id=contracts._ID, name="n", platform="windows", protocol="1.0.0")  # no queue


def test_the_notify_state_has_critical_high_stop_and_approvals():
    notify = next(s for s in contracts.SAMPLES if s.type == "notify")
    assert set(type(notify.state).model_fields) == {
        "version",
        "reports",
        "critical",
        "stop",
        "approvals",
        "core_down",
        "home",
        "places",
        "call",
    }
    assert notify.state.places[0].name
    assert (
        contracts.Place.model_fields["radius_m"].annotation
        is contracts.Home.model_fields["radius_m"].annotation
        is float
    )
    assert contracts.State(place="").place == ""  # "" = in no named place; None = unchanged
    assert "high" in type(notify.state.reports).model_fields


def test_look_and_looked_are_in_the_protocol():
    assert {"look", "looked"} <= contracts.control_types
    look = contracts.from_link.validate_json('{"type": "look", "seq": 4, "screenshot": true, "monitor": "all"}')
    assert (look.seq, look.screenshot, look.monitor) == (4, True, "all")
    looked = contracts.from_device.validate_json(
        json.dumps(
            {
                "type": "looked",
                "seq": 4,
                "outcome": "ok",
                "note": None,
                "app": "a",
                "host": None,
                "nodes": [],
                "screenshot": False,
                "width": 1,
                "height": 1,
            }
        )
    )
    assert looked.outcome == "ok"
    assert contracts.Looked.refused(1, "failed").outcome == "failed"
    for outcome in ("locked", "nope"):  # a locked screen is read, not refused (owner, 2026-12-13)
        with pytest.raises(ValidationError):
            contracts.from_device.validate_json(
                json.dumps({**json.loads(looked.model_dump_json()), "outcome": outcome})
            )


def test_file_messages_carry_free_json_and_a_known_op():
    request = contracts.from_link.validate_json(
        json.dumps(
            {
                "type": "file_request",
                "request": contracts._ID,
                "op": "search",
                "args": {"path": "/x", "glob": "*.pdf"},
                "roots": ["/x"],
            }
        )
    )
    assert request.args == {"path": "/x", "glob": "*.pdf"} and request.roots == ["/x"]
    with pytest.raises(ValidationError):
        contracts.from_link.validate_json(json.dumps({**json.loads(request.model_dump_json()), "op": "format"}))
    result = contracts.from_device.validate_json(
        json.dumps(
            {
                "type": "file_result",
                "seq": 1,
                "request": contracts._ID,
                "ok": False,
                "data": {"error": "x"},
                "code": "exists",
            }
        )
    )
    assert (result.ok, result.data, result.code) == (False, {"error": "x"}, "exists")
    assert "files" in get_args(contracts.Capability)


def test_the_watch_says_hello_and_sends_health():
    hello = contracts.from_device.validate_python(
        {
            "type": "hello",
            "token": "t",
            "device_id": ID,
            "name": "Watch",
            "platform": "wear",
            "protocol": "1.0.0",
            "capabilities": ["voice", "health"],
            "queue": ID,
        }
    )
    assert hello.platform in contracts.HANDHELD
    sample = {"kind": "heart_rate", "start": AT, "end": AT, "value": 71.5, "low": 64, "high": 90, "id": "hr:1"}
    assert contracts.from_device.validate_python({"type": "health", "seq": 1, "samples": [sample], "removed": []})
    for wrong in ({"value": float("nan")}, {"kind": "stress"}, {"value": -1}):
        with pytest.raises(ValidationError):
            contracts.HealthSample.model_validate(sample | wrong)
    with pytest.raises(ValidationError):  # as long as a sample's own id
        contracts.Health(seq=1, samples=[], removed=["x" * 201])
    assert contracts.State(network="bluetooth").network == "bluetooth"  # the phone's network, lent to its watch
    assert {"health", "health_result"} <= contracts.queued_types and "health_measure" in contracts.ask_types
