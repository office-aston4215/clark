import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from clark.common import hosted

URL = "https://example.supabase.co"
KEY = ec.generate_private_key(ec.SECP256R1())


class FakeJwks:
    """Stands in for PyJWKClient: always the public half of KEY."""

    def __init__(self, key=KEY):
        self.key = key

    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": self.key.public_key()})()


def token(*, key=KEY, aal="aal2", aud="authenticated", exp=3600, sub="user-1", iat=0, client_id=None, **extra) -> str:
    claims = {"sub": sub, "aud": aud, "aal": aal, "exp": int(time.time()) + exp, "iat": int(time.time()) + iat, **extra}
    if client_id:
        claims["client_id"] = client_id
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": "k1"})


def test_verify_returns_the_sub():
    assert hosted.Verifier(URL, jwks=FakeJwks()).claims(token())["sub"] == "user-1"


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"aal": "aal1"}, "aal1"),
        ({"key": ec.generate_private_key(ec.SECP256R1())}, "bad_signature"),
        ({"exp": -hosted.LEEWAY_SECONDS - 10}, "expired"),
        ({"aud": "anon"}, "audience"),
        ({"iat": 120}, "not_yet_valid"),  # beyond the clock leeway
        ({"client_id": "mcp-client"}, "oauth_client"),  # an OAuth client's token is no device token
    ],
)
def test_verify_refuses(kwargs, reason):
    with pytest.raises(hosted.Refused) as refused:
        hosted.Verifier(URL, jwks=FakeJwks()).claims(token(**kwargs))
    assert refused.value.reason == reason


def test_clock_leeway():
    verifier = hosted.Verifier(URL, jwks=FakeJwks())
    assert verifier.claims(token(iat=30))["sub"] == "user-1"  # issued by a clock 30 s ahead of this one
    assert verifier.claims(token(exp=-hosted.LEEWAY_SECONDS + 5))["sub"] == "user-1"


def test_decoded_keeps_oauth_client_tokens():
    """memory's path: `decoded` plus `require_aal2` accepts a client token that `claims` refuses."""
    claims = hosted.require_aal2(hosted.Verifier(URL, jwks=FakeJwks()).decoded(token(client_id="mcp-client")))
    assert claims["client_id"] == "mcp-client"


def test_verify_refuses_garbage_and_hs256():
    verifier = hosted.Verifier(URL, jwks=FakeJwks())
    with pytest.raises(hosted.Refused):
        verifier.claims("not-a-jwt")
    forged = jwt.encode({"sub": "x", "aud": "authenticated", "aal": "aal2"}, "k" * 32, algorithm="HS256")
    with pytest.raises(hosted.Refused):
        verifier.claims(forged)


def test_default_jwks_client_uses_the_project_url_and_silence_timeout():
    client = hosted.Verifier(URL).jwks
    assert client.uri == f"{URL}/auth/v1/.well-known/jwks.json"
    assert client.timeout == hosted.http_pool.SILENCE_SECONDS


def fake_gotrue(seen: list, *, factors=None, verify_status=200):
    factors = [{"id": "f-totp", "factor_type": "totp", "status": "verified"}] if factors is None else factors

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request.method, request.url.path, request.url.query.decode(), request.headers, body))
        path = request.url.path
        if path == "/auth/v1/token" and request.url.params["grant_type"] == "password":
            return httpx.Response(
                200,
                json={
                    "access_token": "aal1-token",
                    "refresh_token": "r1",
                    "expires_in": 3600,
                    "user": {"id": "user-1", "factors": factors},
                },
            )
        if path == "/auth/v1/token" and request.url.params["grant_type"] == "refresh_token":
            return httpx.Response(
                200,
                json={
                    "access_token": "new",
                    "refresh_token": "r3",
                    "expires_in": 3600,
                    "expires_at": 5000,
                    "user": {"id": "user-1"},
                },
            )
        if path == "/auth/v1/factors/f-totp/challenge":
            return httpx.Response(200, json={"id": "ch-1", "type": "totp", "expires_at": 1})
        if path == "/auth/v1/factors/f-totp/verify":
            if verify_status != 200:
                return httpx.Response(
                    verify_status, json={"error_code": "mfa_verification_failed", "msg": "bad 123456"}
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "aal2-token",
                    "refresh_token": "r2",
                    "expires_in": 3600,
                    "expires_at": 4000,
                    "user": {"id": "user-1"},
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_sign_in_walks_password_challenge_verify():
    seen: list = []
    session = hosted.sign_in(URL, "pk", "a@b.c", "pw", "123456", transport=fake_gotrue(seen))
    assert session == hosted.Session("aal2-token", "r2", session.expires_at, "user-1")
    assert abs(session.expires_at - (time.time() + 3600)) < 2
    steps = [(m, p, q) for m, p, q, _, _ in seen]
    assert steps == [
        ("POST", "/auth/v1/token", "grant_type=password"),
        ("POST", "/auth/v1/factors/f-totp/challenge", ""),
        ("POST", "/auth/v1/factors/f-totp/verify", ""),
    ]
    assert seen[0][4] == {"email": "a@b.c", "password": "pw"}
    assert seen[2][4] == {"challenge_id": "ch-1", "code": "123456"}
    assert all(entry[3]["apikey"] == "pk" for entry in seen)
    assert "authorization" not in seen[0][3]
    assert seen[1][3]["authorization"] == seen[2][3]["authorization"] == "Bearer aal1-token"


def test_sign_in_without_a_verified_totp_factor():
    with pytest.raises(hosted.HostedError) as error:
        hosted.sign_in(URL, "pk", "a@b.c", "pw", "1", transport=fake_gotrue([], factors=[]))
    assert error.value.reason == "no_totp_factor"


def test_sign_in_refused_keeps_only_the_reason():
    with pytest.raises(hosted.HostedError) as error:
        hosted.sign_in(URL, "pk", "a@b.c", "pw", "123456", transport=fake_gotrue([], verify_status=400))
    assert error.value.reason == "mfa_verification_failed"
    assert "123456" not in str(error.value)


def test_refresh_sends_the_refresh_token():
    seen: list = []
    session = hosted.refresh(URL, "pk", "r2", transport=fake_gotrue(seen))
    assert session == hosted.Session("new", "r3", session.expires_at, "user-1")
    assert seen[0][2] == "grant_type=refresh_token" and seen[0][4] == {"refresh_token": "r2"}


def test_session_repr_hides_the_tokens():
    text = repr(hosted.Session("access-secret", "refresh-secret", 1, "user-1"))
    assert "access-secret" not in text and "refresh-secret" not in text


def test_signed_in_at():
    amr = [{"method": "password", "timestamp": 100}, {"method": "totp", "timestamp": 250}]
    assert hosted.signed_in_at({"amr": amr}) == 250
    assert hosted.signed_in_at({}) == 0
    odd = [{"timestamp": "300"}, {"timestamp": True}, {"timestamp": None}, {"timestamp": 120.5}]
    assert hosted.signed_in_at({"amr": amr + odd}) == 250  # not a number: ignored, not raised


def test_expiry_from_expires_in():
    body = {
        "access_token": "a",
        "refresh_token": "r",
        "expires_in": 3600,
        "expires_at": int(time.time()) + 10**6,
        "user": {"id": "u"},
    }
    assert abs(hosted._session(body).expires_at - (int(time.time()) + 3600)) <= 2


def test_non_gotrue_4xx_is_not_gotrue():
    with pytest.raises(hosted.HostedError) as proxy:
        hosted._checked(httpx.Response(403, text="<html>Forbidden</html>"))
    assert proxy.value.gotrue is False and proxy.value.status == 403
    with pytest.raises(hosted.HostedError) as gotrue:
        hosted._checked(httpx.Response(400, json={"error_code": "refresh_token_not_found"}))
    assert gotrue.value.gotrue is True
