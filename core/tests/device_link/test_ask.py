"""`/ask/<device id>` on device-link's listener: the fixtures of test_control.py (a fake database, test keys)."""

import json
import uuid

import pytest
from tests.device_link import test_control
from tests.device_link.test_control import KEY, a_device, closed, recv
from websockets.asyncio.client import connect

from clark.common import config
from clark.device_link import ask, control
from clark.protocol.contracts import (
    FileRequest,
    FileResult,
    HealthMeasure,
    HealthResult,
    Location,
    LocationRequest,
    NotificationReply,
    NotificationResult,
    from_link,
)

link = test_control.link  # the same fixture

NOW = "2026-12-12T10:00:00Z"


def an_asker(link, device_id, **headers):
    return connect(f"ws://127.0.0.1:{link.port}/ask/{device_id}", additional_headers={"X-Clark-Key": KEY, **headers})


async def test_location_round_trip(link):
    request = uuid.uuid4()
    async with a_device(link) as phone, an_asker(link, phone.device_id) as ws:
        await ws.send(LocationRequest(request=request).model_dump_json())
        assert from_link.validate_json(await recv(phone)) == LocationRequest(request=request)
        assert link.asks[request] is not None
        await phone.send(
            Location(seq=1, request=request, lat=37.5, lon=127.0, accuracy_m=12.0, at=NOW, error=None).model_dump_json()
        )
        answer = json.loads(await recv(ws))
        assert answer["type"] == "location" and answer["lat"] == 37.5 and answer["error"] is None
        assert (await closed(ws))[0] == 1000
    assert request not in link.asks


async def test_health_measure_round_trip(link):
    request = uuid.uuid4()
    async with a_device(link) as watch, an_asker(link, watch.device_id) as ws:
        await ws.send(HealthMeasure(request=request).model_dump_json())
        assert from_link.validate_json(await recv(watch)) == HealthMeasure(request=request)
        await watch.send(HealthResult(seq=1, request=request, bpm=72, at=NOW, error=None).model_dump_json())
        assert json.loads(await recv(ws))["bpm"] == 72


async def test_reply_result_round_trip(link):
    request = uuid.uuid4()
    async with a_device(link) as phone, an_asker(link, phone.device_id) as ws:
        await ws.send(NotificationReply(request=request, key="k", text="ok").model_dump_json())
        assert from_link.validate_json(await recv(phone)) == NotificationReply(request=request, key="k", text="ok")
        await phone.send(NotificationResult(seq=1, request=request, ok=True, detail=None).model_dump_json())
        assert json.loads(await recv(ws))["ok"] is True


async def test_offline_answers_at_once(link):
    async with an_asker(link, str(uuid.uuid4())) as ws:
        await ws.send(LocationRequest(request=uuid.uuid4()).model_dump_json())
        assert json.loads(await recv(ws)) == {"error": "offline"}
        assert (await closed(ws))[0] == 1000


async def test_timeout_after_ask_seconds(link, monkeypatch):
    monkeypatch.setattr(ask, "ASK_SECONDS", 0.1)
    request = uuid.uuid4()
    async with a_device(link) as phone, an_asker(link, phone.device_id) as ws:
        await ws.send(LocationRequest(request=request).model_dump_json())
        await recv(phone)
        assert json.loads(await recv(ws)) == {"error": "timeout"}
        await closed(ws)
        assert request not in link.asks  # the waiter is gone, so the late answer below finds none
        await phone.send(
            Location(seq=1, request=request, lat=1.0, lon=2.0, accuracy_m=3.0, at=NOW, error=None).model_dump_json()
        )
        assert json.loads(await recv(phone))["type"] == "ack"  # a dropped answer: the connection stays up and acked


async def test_answer_from_another_device_dropped(link):
    request = uuid.uuid4()
    async with a_device(link) as phone, a_device(link) as other, an_asker(link, phone.device_id) as ws:
        await ws.send(LocationRequest(request=request).model_dump_json())
        await recv(phone)
        await other.send(NotificationResult(seq=1, request=request, ok=True, detail=None).model_dump_json())
        assert json.loads(await recv(other))["type"] == "ack"
        assert request in link.asks  # still waiting for the asked phone
        await phone.send(NotificationResult(seq=1, request=request, ok=True, detail=None).model_dump_json())
        assert json.loads(await recv(ws))["ok"] is True


async def test_remote_origin_refused(link):
    async with a_device(link) as phone:
        for headers in ({"Origin": "http://evil.example"}, {"Cf-Connecting-Ip": "203.0.113.9"}, {"Cf-Ray": "8a1b"}):
            with pytest.raises(Exception, match="403"):
                async with an_asker(link, phone.device_id, **headers):
                    pass


async def test_wrong_key_refused_and_bad_message(link, monkeypatch):
    async with a_device(link) as phone:
        async with an_asker(link, phone.device_id, **{"X-Clark-Key": "wrong"}) as ws:
            assert (await closed(ws))[0] == control.REFUSED
        monkeypatch.setattr(config, "control_key", lambda: None)  # no key made yet: everyone is refused
        async with an_asker(link, phone.device_id) as ws:
            assert (await closed(ws))[0] == control.REFUSED
        monkeypatch.setattr(config, "control_key", lambda: KEY)
        async with an_asker(link, phone.device_id) as ws:  # not an ask message
            await ws.send(json.dumps({"type": "stop"}))
            assert (await closed(ws))[0] == control.BROKEN


async def test_file_result_reaches_the_asker_but_never_the_row(link, monkeypatch):
    seen = []
    real = link.db.rpc

    async def rpc(name, **args):
        seen.append(args["p_message"])
        return await real(name, **args)

    monkeypatch.setattr(link.db, "rpc", rpc)
    request = uuid.uuid4()
    asked = FileRequest(request=request, op="read", args={"path": "C:\\a.txt"}, roots=["C:\\"])
    async with a_device(link) as laptop, an_asker(link, laptop.device_id) as ws:
        await ws.send(asked.model_dump_json())
        assert from_link.validate_json(await recv(laptop)) == asked
        await laptop.send(
            FileResult(
                seq=1, request=request, ok=True, data={"text": "secret", "next": None, "sha256": None}, code=None
            ).model_dump_json()
        )
        assert json.loads(await recv(ws))["data"]["text"] == "secret"
        assert json.loads(await recv(laptop))["type"] == "ack"
    assert [m["type"] for m in seen] == ["file_result"] and "data" not in seen[0]
