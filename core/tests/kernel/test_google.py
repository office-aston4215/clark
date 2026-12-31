import asyncio
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from clark.kernel import google

CLIENT = json.dumps({"client_id": "cid", "client_secret": "csecret"})


@pytest.fixture
def vault(monkeypatch):
    """A fake keyring under service clark.core; the real one is never touched."""
    store = {("clark.core", "google.oauth_client"): CLIENT}
    monkeypatch.setattr(google.keyring, "get_password", lambda s, n: store.get((s, n)))
    monkeypatch.setattr(google.keyring, "set_password", lambda s, n, v: store.__setitem__((s, n), v))
    monkeypatch.setattr(google.keyring, "delete_password", lambda s, n: store.pop((s, n)))
    return store


def signed(pubsub=False, state=None):
    """A started sign-in and the redirect query its browser would bring back (the code, its state)."""
    sign_in = google.start(pubsub, False)
    return sign_in, {"code": "the-code", "state": sign_in.state if state is None else state}


def google_server(requests):
    def handle(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        if req.url.path == "/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "at-1",
                    "expires_in": 3600,
                    "refresh_token": "rt-1",
                    "scope": " ".join([*google.SCOPES, google.PUBSUB_SCOPE]),
                },
            )
        if req.url.path == "/v1/userinfo":
            return httpx.Response(200, json={"email": "owner@example.com"})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_sign_in_rejects_wrong_state(vault):
    requests = []
    sign_in, query = signed(state="other")
    with pytest.raises(google.GoogleError, match="state_mismatch"):
        google.finish(sign_in, query, transport=google_server(requests))
    assert requests == []
    assert not any(name.startswith("google:") for _, name in vault)


def test_sign_in_stores_granted_scopes(vault, caplog):
    caplog.set_level("DEBUG")
    google.finish(*signed(pubsub=True), transport=google_server([]))
    stored = json.loads(vault[("clark.core", "google:owner@example.com")])
    assert stored == {"refresh_token": "rt-1", "scopes": [*google.SCOPES, google.PUBSUB_SCOPE]}
    assert google.DRIVE_SCOPE in google.granted_scopes("owner@example.com")
    assert "googleapis.com/auth" not in caplog.text


def test_entry_without_scopes_lacks_drive(vault):
    vault[("clark.core", "google:a@example.com")] = json.dumps({"refresh_token": "rt-1"})
    assert google.granted_scopes("a@example.com") == []


def test_sign_in_stores_refresh_token_only(vault, caplog):
    caplog.set_level("DEBUG")
    requests = []
    sign_in, query = signed(pubsub=True)
    seen = parse_qs(urlparse(sign_in.url).query)
    assert google.finish(sign_in, query, transport=google_server(requests)) == "owner@example.com"
    assert json.loads(vault[("clark.core", "google:owner@example.com")])["refresh_token"] == "rt-1"
    assert seen["redirect_uri"] == ["https://clark.aston4215.com/ui/google/callback"]
    assert seen["code_challenge_method"] == ["S256"]
    assert seen["access_type"] == ["offline"]
    assert seen["prompt"] == ["consent select_account"]
    assert seen["scope"][0].split() == [*google.SCOPES, google.PUBSUB_SCOPE]
    exchange = parse_qs(requests[0].content.decode())
    assert exchange["code"] == ["the-code"] and exchange["code_verifier"] == [sign_in.verifier]
    assert exchange["redirect_uri"] == seen["redirect_uri"]
    for secret in ("rt-1", "at-1", "the-code", "csecret"):
        assert secret not in caplog.text


def test_sign_in_failed_exchange_gives_reason_only(vault):
    def handle(req):
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Bad Request"})

    with pytest.raises(google.GoogleError) as e:
        google.finish(*signed(), transport=httpx.MockTransport(handle))
    assert (e.value.reason, e.value.status) == ("invalid_grant", 400)


def connected(vault):
    vault[("clark.core", "google:owner@example.com")] = json.dumps({"refresh_token": "rt-1"})


async def test_call_refreshes_and_retries_once_on_401(vault):
    connected(vault)
    tokens = iter(["at-1", "at-2"])
    seen = []

    def handle(req):
        if req.url.path == "/token":
            assert parse_qs(req.content.decode())["refresh_token"] == ["rt-1"]
            return httpx.Response(200, json={"access_token": next(tokens), "expires_in": 3600})
        seen.append(req.headers["authorization"])
        if req.headers["authorization"] == "Bearer at-1":
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        return httpx.Response(200, json={"ok": True})

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    assert await api.call("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile") == {"ok": True}
    assert seen == ["Bearer at-1", "Bearer at-2"]


def scope_refused(kind):
    """The two shapes in which Google refuses a token that lacks a scope: Gmail, Calendar and Drive; FCM."""
    error: dict = {"code": 403, "status": "PERMISSION_DENIED"}
    if kind == "insufficientPermissions":
        return httpx.Response(403, json={"error": error | {"errors": [{"reason": kind}]}})
    return httpx.Response(403, json={"error": error | {"details": [{"reason": kind, "domain": "googleapis.com"}]}})


@pytest.mark.parametrize("how", ["fetch", "download"])
@pytest.mark.parametrize(
    ("kind", "good", "calls", "reason"),
    [
        ("insufficientPermissions", "at-2", 2, None),
        ("ACCESS_TOKEN_SCOPE_INSUFFICIENT", "at-2", 2, None),
        (
            "insufficientPermissions",
            None,
            2,
            "insufficientPermissions",
        ),  # the owner did not give it: the error as it was
        ("ACCESS_TOKEN_SCOPE_INSUFFICIENT", None, 2, "PERMISSION_DENIED"),
        ("insufficientFilePermissions", "at-2", 1, "PERMISSION_DENIED"),
    ],
)
async def test_a_token_from_before_a_scope_was_given_is_refreshed_once(vault, tmp_path, how, kind, good, calls, reason):
    connected(vault)
    tokens, seen = iter(["at-1", "at-2"]), []

    def handle(req):
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": next(tokens), "expires_in": 3600})
        seen.append(req.headers["authorization"])
        return httpx.Response(200, content=b"x") if seen[-1] == f"Bearer {good}" else scope_refused(kind)

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    run = api.fetch("POST", URL, retry=False) if how == "fetch" else api.download(URL, tmp_path / "f")
    if reason:
        with pytest.raises(google.GoogleError) as e:
            await run
        assert (e.value.reason, e.value.status) == (reason, 403)
    else:
        await run
    assert len(seen) == calls


async def test_a_refresh_stores_the_scopes_of_an_account_connected_before_they_were(vault):
    connected(vault)
    said = {"access_token": "at-1", "expires_in": 3600, "scope": f"openid {google.DRIVE_SCOPE}"}
    api = google.GoogleApi(
        "owner@example.com",
        httpx.MockTransport(lambda req: httpx.Response(200, json=said if req.url.path == "/token" else {"ok": True})),
    )
    await api.call("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile")
    assert google.granted_scopes("owner@example.com") == ["openid", google.DRIVE_SCOPE]
    assert json.loads(vault[("clark.core", "google:owner@example.com")])["refresh_token"] == "rt-1"


async def test_call_raises_reason(vault):
    connected(vault)

    def handle(req):
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        if req.method == "DELETE":
            return httpx.Response(204)
        body = {"error": {"code": 404, "status": "NOT_FOUND", "errors": [{"reason": "notFound"}]}}
        return httpx.Response(404, json=body)

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    assert await api.call("DELETE", "https://www.googleapis.com/calendar/v3/x") == {}
    with pytest.raises(google.GoogleError) as e:
        await api.call("GET", "https://www.googleapis.com/calendar/v3/x")
    assert (e.value.reason, e.value.status) == ("notFound", 404)


async def test_invalid_grant_is_google_error(vault):
    connected(vault)
    transport = httpx.MockTransport(lambda req: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(google.GoogleError) as e:
        await google.GoogleApi("owner@example.com", transport).call("GET", "https://x.googleapis.com/")
    assert e.value.reason == "invalid_grant"


async def test_not_connected(vault):
    with pytest.raises(google.NotConnected):
        await google.GoogleApi("nobody@example.com").call("GET", "https://x.googleapis.com/")
    with pytest.raises(google.NotConnected):
        google.credentials("nobody@example.com")


def test_credentials(vault):
    connected(vault)
    c = google.credentials("owner@example.com")
    assert (c.refresh_token, c.client_id, c.client_secret, c.token_uri) == (
        "rt-1",
        "cid",
        "csecret",
        "https://oauth2.googleapis.com/token",
    )


def test_forget_revokes_and_deletes(vault):
    connected(vault)
    revoked = []

    def handle(req):
        revoked.append(parse_qs(req.content.decode())["token"])
        return httpx.Response(200)

    google.forget("owner@example.com", transport=httpx.MockTransport(handle))
    assert revoked == [["rt-1"]]
    assert ("clark.core", "google:owner@example.com") not in vault


def test_path_segment():
    assert google.path_segment("a/b@c") == "a%2Fb%40c"
    for bad in ("", ".", ".."):
        with pytest.raises(ValueError):
            google.path_segment(bad)


async def test_one_client_per_api_with_the_silence_timeout(vault):
    connected(vault)

    def handle(req):
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        return httpx.Response(200, json={"ok": True})

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    await api.call("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile")
    first = api._client
    await api.call("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile")
    assert api._client is first
    assert first.timeout == httpx.Timeout(120, pool=None)  # waiting for a free connection is not silence


def test_sign_in_redirect_without_code_is_a_google_error(vault):
    sign_in = google.start(False, False)
    with pytest.raises(google.GoogleError, match="no_code"):
        google.finish(sign_in, {"state": sign_in.state}, transport=google_server([]))
    with pytest.raises(google.GoogleError, match="access_denied"):
        google.finish(sign_in, {"state": sign_in.state, "error": "access_denied"}, transport=google_server([]))


def test_a_new_event_loop_closes_the_old_client(vault):
    """`api_for` is process-wide; a client made on a loop that has ended is closed, not left behind."""
    connected(vault)

    def handle(req):
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        return httpx.Response(200, json={"ok": True})

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    url = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
    asyncio.run(api.call("GET", url))
    first = api._client
    asyncio.run(api.call("GET", url))
    assert api._client is not first and first.is_closed


# --- retries ---------------------------------------------------------------------------------------------

URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"


class Fake:
    """A recording sleep that moves a fake wall clock, so the backoff runs at once."""

    def __init__(self, now: float = 1_000_000.0):
        self.now, self.sleeps = now, []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self):
        return self.now


def scripted(responses, seen=None):
    """A transport answering /token, then each call of the API with the next of `responses` (the last repeats)."""
    queue = list(responses)

    def handle(req):
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        if seen is not None:
            seen.append(req)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.MockTransport(handle)


def api_with(vault, responses, fake, seen=None):
    connected(vault)
    return google.GoogleApi("owner@example.com", scripted(responses, seen), sleep=fake.sleep, clock=fake.clock)


def status(code, **kwargs):
    return httpx.Response(code, **kwargs)


OK = httpx.Response(200, json={"ok": True})


async def test_429_retried_with_backoff(vault):
    fake = Fake()
    api = api_with(vault, [status(429), status(429), OK], fake)
    assert await api.call("GET", URL) == {"ok": True}
    assert fake.sleeps == [1, 2]


async def test_5xx_backoff_caps_at_60(vault):
    fake = Fake()
    api = api_with(vault, [status(503)] * 8 + [OK], fake)
    assert await api.call("GET", URL) == {"ok": True}
    assert fake.sleeps == [1, 2, 4, 8, 16, 32, 60, 60]


async def test_retry_after_seconds_and_http_date(vault):
    import email.utils

    fake = Fake()
    date = email.utils.formatdate(fake.now + 7 + 45, usegmt=True)  # 45 s ahead once the first wait (7 s) has passed
    api = api_with(
        vault, [status(429, headers={"Retry-After": "7"}), status(503, headers={"Retry-After": date}), OK], fake
    )
    assert await api.call("GET", URL) == {"ok": True}
    assert fake.sleeps == [7, 45]  # (a wait above 60 s is capped: see the next test)


async def test_retry_after_is_capped_and_a_zoneless_date_is_utc(vault):
    import email.utils

    past = "Thu, 01 Jan 1970 00:00:00 GMT"  # before the fake clock
    fake = Fake()
    api = api_with(
        vault, [status(429, headers={"Retry-After": "86400"}), status(429, headers={"Retry-After": past}), OK], fake
    )
    assert await api.call("GET", URL) == {"ok": True}
    assert fake.sleeps == [60, 0]  # capped at GOOGLE_BACKOFF_MAX_SECONDS; a past date waits nothing
    fake = Fake()
    zoneless = email.utils.formatdate(fake.now + 30, usegmt=True).replace(" GMT", "")  # "... 12:00:00", no zone
    api = api_with(vault, [status(429, headers={"Retry-After": zoneless}), OK], fake)
    await api.call("GET", URL)
    assert fake.sleeps == [30]


async def test_rate_limit_403_retried_other_403_not(vault):
    def forbidden(reason):
        return status(403, json={"error": {"errors": [{"reason": reason}]}})

    fake = Fake()
    api = api_with(vault, [forbidden("userRateLimitExceeded"), OK], fake)
    assert await api.call("GET", URL) == {"ok": True}
    assert fake.sleeps == [1]
    fake = Fake()
    api = api_with(vault, [forbidden("forbidden")], fake)
    with pytest.raises(google.GoogleError) as e:
        await api.call("GET", URL)
    assert (e.value.reason, e.value.status) == ("forbidden", 403) and fake.sleeps == []


async def test_post_5xx_not_retried_unless_idempotent(vault):
    """A 5xx on a POST does not prove nothing happened (a mail sent twice); a 429 is refused before processing."""
    fake, seen = Fake(), []
    api = api_with(vault, [status(503), OK], fake, seen)
    with pytest.raises(google.GoogleError) as e:
        await api.call("POST", URL, json={})
    assert e.value.status == 503 and len(seen) == 1 and fake.sleeps == []
    api = api_with(vault, [status(503), OK], Fake())
    assert await api.call("POST", URL, json={}, idempotent=True) == {"ok": True}
    fake = Fake()
    api = api_with(vault, [status(429), OK], fake)
    assert await api.call("POST", URL, json={}) == {"ok": True} and fake.sleeps == [1]


async def test_retry_false_fails_at_once(vault):
    fake, seen = Fake(), []
    api = api_with(vault, [status(503), OK], fake, seen)
    with pytest.raises(google.GoogleError):
        await api.call("GET", URL, retry=False)
    assert len(seen) == 1 and fake.sleeps == []


async def test_lasting_failure_reported_once_then_again_after_success(vault, monkeypatch):
    reports = []

    async def report(text):
        reports.append(text)

    monkeypatch.setattr(google.GoogleApi, "report", report)
    slow = status(503, headers={"Retry-After": "300"})  # waits 60 s each: 10 waits pass 600 s
    api = api_with(vault, [slow] * 11 + [OK] + [slow] * 11 + [OK], Fake())
    assert await api.call("GET", URL) == {"ok": True}
    assert len(reports) == 1  # the 600 s mark passes once; later failures of the same run stay quiet
    assert "owner@example.com" in reports[0] and "10 minutes" in reports[0] and "keeps retrying" in reports[0]
    assert await api.call("GET", URL) == {"ok": True}
    assert len(reports) == 2  # a success ended the run, so a new one reports again


async def test_failing_report_is_only_logged(vault, monkeypatch):
    async def report(text):
        raise RuntimeError("db down")

    monkeypatch.setattr(google.GoogleApi, "report", report)
    api = api_with(vault, [status(503, headers={"Retry-After": "60"})] * 11 + [OK], Fake())
    assert await api.call("GET", URL) == {"ok": True}


async def test_cancel_during_backoff(vault):
    seen = []

    async def sleep(seconds):
        await asyncio.Event().wait()

    connected(vault)
    api = google.GoogleApi("owner@example.com", scripted([status(503), OK], seen), sleep=sleep)
    task = asyncio.create_task(api.call("GET", URL))
    async with asyncio.timeout(5):
        while not seen:
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(seen) == 1


async def test_fetch_returns_raw_bytes(vault):
    body = b"\x00\xffnot json"
    api = api_with(vault, [status(200, content=body)], Fake())
    response = await api.fetch("GET", URL, params={"alt": "media"})
    assert response.content == body


async def test_fetch_sends_content_bytes(vault):
    seen = []
    api = api_with(vault, [OK], Fake(), seen)
    await api.fetch("POST", URL, content=b"raw", headers={"Content-Type": "text/plain"})
    assert seen[0].content == b"raw" and seen[0].headers["content-type"] == "text/plain"


async def test_silence_timeout_not_retried(vault):
    seen = []
    fake = Fake()
    api = api_with(vault, [httpx.ReadTimeout("silent")], fake, seen)
    with pytest.raises(httpx.ReadTimeout):
        await api.call("GET", URL)
    assert len(seen) == 1 and fake.sleeps == []


def test_a_reconnect_with_another_account_stores_nothing(vault):
    sign_in = google.start(False, False, "other@example.com")
    assert "login_hint=other%40example.com" in sign_in.url
    with pytest.raises(google.GoogleError, match="another_account"):
        google.finish(
            sign_in, {"code": "c", "state": sign_in.state}, expect="other@example.com", transport=google_server([])
        )
    assert not any(name.startswith("google:") for _, name in vault)


def test_adding_an_account_that_is_connected_stores_nothing(vault):
    connected(vault)
    before = dict(vault)
    sign_in, query = signed()
    with pytest.raises(google.AlreadyConnected) as e:
        google.finish(sign_in, query, known=["x@example.com", "Owner@Example.com"], transport=google_server([]))
    assert e.value.email == "Owner@Example.com" and vault == before


async def test_the_last_refresh_is_kept_as_evidence(vault):
    connected(vault)
    answers = [
        httpx.Response(200, json={"access_token": "at", "expires_in": 3600}),
        httpx.Response(503),
        httpx.Response(400, json={"error": "invalid_grant"}),
    ]
    api = google.GoogleApi("owner@example.com", httpx.MockTransport(lambda req: answers.pop(0)))
    assert api.checked is None
    await api.check()
    good = api.checked
    assert good and good[1] is None
    with pytest.raises(google.GoogleError):
        await api.check()
    assert api.checked == good  # Google being down says nothing about the sign-in
    with pytest.raises(google.GoogleError):
        await api.check()
    assert api.checked and api.checked[1] == "invalid_grant"


@pytest.mark.parametrize("swapped", [True, False])
async def test_a_refresh_the_reconnect_overtook_says_nothing_about_the_new_sign_in(vault, swapped):
    connected(vault)
    asked, answer = asyncio.Event(), asyncio.Event()

    async def handle(req):
        asked.set()
        await answer.wait()
        return httpx.Response(400, json={"error": "invalid_grant"})

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    check = asyncio.create_task(api.check())
    await asked.wait()
    if swapped:
        vault[("clark.core", "google:owner@example.com")] = json.dumps({"refresh_token": "rt-2"})
    api.checked = None
    answer.set()
    with pytest.raises(google.GoogleError):
        await check
    assert (api.checked is None) == swapped


def test_a_reconnect_keeps_the_spelling_of_the_account(vault):
    sign_in = google.start(False, False, "Owner@Example.com")
    query = {"code": "c", "state": sign_in.state}
    assert google.finish(sign_in, query, expect="Owner@Example.com", transport=google_server([])) == "Owner@Example.com"
    assert [name for _, name in vault if name.startswith("google:")] == ["google:Owner@Example.com"]


@pytest.mark.parametrize("refused", [False, True])  # no token yet, and one that Google stopped taking
async def test_calls_that_need_a_token_together_share_one_refresh(vault, refused):
    connected(vault)
    refreshes = []

    async def handle(req):
        await asyncio.sleep(0.01)
        if req.url.path == "/token":
            refreshes.append(1)
            return httpx.Response(200, json={"access_token": f"at-{len(refreshes)}", "expires_in": 3600})
        good = not refused or req.headers["authorization"] == "Bearer at-2"
        return (
            httpx.Response(200, json={}) if good else httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        )

    api = google.GoogleApi("owner@example.com", httpx.MockTransport(handle))
    await asyncio.gather(*(api.call("GET", "https://gmail.googleapis.com/x") for _ in range(8)))
    assert len(refreshes) == (2 if refused else 1)
