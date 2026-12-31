import json

import httpx
import pytest

from clark.external import hub

GIVEN = {"host": "clark.example.com/abcdefghij", "tunnel_token": "tt-9f3a", "push_key": "pk-7b2e"}


def answering(status, body, seen=None):
    def handle(request):
        if seen is not None:
            seen.append(request)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body))

    return httpx.MockTransport(handle)


def test_the_address_is_asked_for_with_the_sign_in():
    seen = []
    given = hub.address("access-1", True, transport=answering(200, GIVEN, seen))
    assert (given.host, given.tunnel_token, given.push_key) == tuple(GIVEN.values())
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", f"{hub.HUB_URL}/address")
    assert request.headers["Authorization"] == "Bearer access-1" and json.loads(request.content) == {"move": True}
    assert "tt-9f3a" not in repr(given) and "pk-7b2e" not in repr(given)


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (409, {"error": "main_pc_exists"}, "main_pc_exists"),
        (502, b"<html>access-1</html>", "http_error"),
        (500, ["access-1"], "http_error"),
        (200, b"not json", "answer"),
        (200, {**GIVEN, "host": "evil.example/x y"}, "answer"),
        (200, {**GIVEN, "tunnel_token": ""}, "answer"),
        (200, {"host": GIVEN["host"]}, "answer"),
        (0, httpx.ConnectError("access-1"), "ConnectError"),
    ],
)
def test_a_refusal_is_a_short_word_and_tells_no_secret(status, body, reason):
    with pytest.raises(hub.HubError) as e:
        hub.address("access-1", False, transport=answering(status, body))
    assert (e.value.reason, e.value.status) == (reason, status or None)
    assert "access-1" not in str(e.value) and "tt-9f3a" not in str(e.value)


async def test_a_push_carries_the_key_and_the_message():
    seen = []
    await hub.push("pk", "device-1", {"version": "3"}, "high", transport=answering(204, b"", seen))
    (request,) = seen
    assert str(request.url) == f"{hub.HUB_URL}/push" and request.headers["Authorization"] == "Bearer pk"
    assert json.loads(request.content) == {"token": "device-1", "data": {"version": "3"}, "priority": "high"}
    with pytest.raises(hub.HubError) as e:
        await hub.push("pk", "device-1", {}, "high", transport=answering(410, {"error": "UNREGISTERED"}))
    assert (e.value.reason, e.value.status) == ("UNREGISTERED", 410)
