import httpx
import pytest

from clark.kernel import google
from clark.notifier import fcm


class FakeApi:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    async def call(self, method, url, *, json=None, **_):
        self.calls.append((method, url, json))
        if self.error:
            raise self.error
        return {"name": "projects/p/messages/1"}


async def test_send_body():
    api = FakeApi()
    await fcm.send(api, "proj-1", "tok", {"version": "3", "reports": "2"}, "normal")
    assert api.calls == [
        (
            "POST",
            "https://fcm.googleapis.com/v1/projects/proj-1/messages:send",
            {
                "message": {
                    "token": "tok",
                    "data": {"version": "3", "reports": "2"},
                    "android": {"priority": "normal", "collapse_key": "clark"},
                }
            },
        )
    ]


async def test_unregistered_and_other_errors():
    with pytest.raises(fcm.Unregistered):
        await fcm.send(FakeApi(google.GoogleError("UNREGISTERED", 404)), "p", "t", {}, "high")
    with pytest.raises(google.GoogleError) as e:
        await fcm.send(FakeApi(google.GoogleError("PERMISSION_DENIED", 403)), "p", "t", {}, "high")
    assert not isinstance(e.value, fcm.Unregistered)


def test_reason_reads_fcm_error_code():
    body = {
        "error": {
            "code": 404,
            "status": "NOT_FOUND",
            "details": [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": "UNREGISTERED"}],
        }
    }
    assert google._reason(httpx.Response(404, json=body)) == "UNREGISTERED"
    assert google._reason(httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})) == "NOT_FOUND"
