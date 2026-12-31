"""The owner's sign-in against the hosted Supabase sign-in project, and checks of its access tokens (D-AY).

Devices authenticate to `device-link` with this session: email and password, then the TOTP factor, which upgrades the
session to aal2. `url` and `publishable_key` come from setting `devices.auth`; callers read it. Nothing here logs or
puts a password, a code or a token into an exception: a refused call raises HostedError with GoTrue's error code only.
"""

import time
from dataclasses import dataclass, field

import httpx
import jwt

from clark.common import http_pool

HOSTED_URL = "https://lnnqtagjkkyzbnltcphf.supabase.co"  # the sign-in project, as in setting `devices.auth`
HOSTED_KEY = "sb_publishable_hQQ-rZ8wSaKt9Ziaw3X76g_02iZXY__"  # its publishable key: public
# ponytail: stored settings only are read with it; delete it once every device runs a version with the new project
OLD_HOSTED_URL = "https://somwfqssrvdlwpptshyl.supabase.co"
LEEWAY_SECONDS = 30  # clock skew allowed on a token's `exp` and `iat`: this PC's clock against GoTrue's


class HostedError(Exception):
    """`gotrue` is True when the refusal was GoTrue's own JSON (error_code or error); a proxy's 403 page is not."""

    def __init__(self, reason: str, status: int | None = None, gotrue: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.gotrue = gotrue


class Refused(Exception):
    """A token that must not be trusted; `reason` is a short word: expired, not_yet_valid, audience, bad_signature,
    unknown_key, malformed, the `aal` found (aal1, no_aal) or oauth_client."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: int  # unix seconds
    user_id: str


def _checked(response: httpx.Response) -> dict:
    if not response.is_success:
        try:
            body = response.json()
            reason = body.get("error_code") or body.get("error")
        except (ValueError, AttributeError):  # not JSON, or JSON that is not an object
            reason = None
        raise HostedError(str(reason or "http_error"), response.status_code, gotrue=bool(reason))
    return response.json()


def _session(body: dict) -> Session:
    # expires_in counts from now on this device's clock; expires_at is the server's clock, used only without it
    expires_at = int(time.time()) + body["expires_in"] if "expires_in" in body else body["expires_at"]
    return Session(body["access_token"], body["refresh_token"], expires_at, body["user"]["id"])


def sign_in(
    url: str,
    publishable_key: str,
    email: str,
    password: str,
    totp: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> Session:
    """Password grant, then the user's verified TOTP factor: challenge and verify. The verify response is the aal2
    session."""
    with httpx.Client(
        base_url=f"{url}/auth/v1", headers={"apikey": publishable_key}, timeout=http_pool.TIMEOUT, transport=transport
    ) as http:
        first = _checked(
            http.post("/token", params={"grant_type": "password"}, json={"email": email, "password": password})
        )
        factor = next(
            (
                f
                for f in first["user"].get("factors") or []
                if f.get("factor_type") == "totp" and f.get("status") == "verified"
            ),
            None,
        )
        if factor is None:
            raise HostedError("no_totp_factor")
        auth = {"Authorization": f"Bearer {first['access_token']}"}
        challenge = _checked(http.post(f"/factors/{factor['id']}/challenge", headers=auth))
        return _session(
            _checked(
                http.post(
                    f"/factors/{factor['id']}/verify",
                    headers=auth,
                    json={"challenge_id": challenge["id"], "code": totp},
                )
            )
        )


def refresh(
    url: str, publishable_key: str, refresh_token: str, *, transport: httpx.BaseTransport | None = None
) -> Session:
    """A refresh keeps the session's aal: an aal2 refresh token gives an aal2 access token."""
    with httpx.Client(
        base_url=f"{url}/auth/v1", headers={"apikey": publishable_key}, timeout=http_pool.TIMEOUT, transport=transport
    ) as http:
        return _session(
            _checked(http.post("/token", params={"grant_type": "refresh_token"}, json={"refresh_token": refresh_token}))
        )


class Verifier:
    """Checks access tokens against the project's JWKS. `jwks` is anything with `get_signing_key_from_jwt(token)`;
    by default a PyJWKClient whose fetch waits the same silence as every other call (its own default is 30 s)."""

    def __init__(self, url: str, *, jwks=None):
        self.jwks = jwks or jwt.PyJWKClient(f"{url}/auth/v1/.well-known/jwks.json", timeout=http_pool.SILENCE_SECONDS)

    def claims(self, token: str) -> dict:
        """The token's verified claims (`sub`, `exp`, ...) for the device path: `decoded`, then `require_aal2`, then
        Refused("oauth_client") for a token with `client_id`. memory, which takes exactly those, uses `decoded`."""
        claims = require_aal2(self.decoded(token))
        if "client_id" in claims:
            # a third-party client of Supabase's OAuth server, not the owner's own sign-in
            raise Refused("oauth_client")
        return claims

    def decoded(self, token: str) -> dict:
        """The claims of a live token of this project (signature, audience, expiry), whatever its `aal`.
        memory: OAuth client tokens (with `client_id`) are expected here."""
        try:
            key = self.jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["ES256"],
                audience="authenticated",
                options={"require": ["exp", "sub", "aud"]},
                leeway=LEEWAY_SECONDS,
            )
        except jwt.ExpiredSignatureError:
            raise Refused("expired") from None
        except jwt.ImmatureSignatureError:
            raise Refused("not_yet_valid") from None  # `iat` or `nbf` ahead of this clock by more than the leeway
        except jwt.InvalidAudienceError:
            raise Refused("audience") from None
        except jwt.InvalidSignatureError:
            raise Refused("bad_signature") from None
        except jwt.PyJWKClientConnectionError:
            raise  # the key set could not be fetched: not the token's fault
        except jwt.PyJWKClientError:
            raise Refused("unknown_key") from None  # a kid the project does not publish (even after a refetch)
        except jwt.InvalidTokenError:
            raise Refused("malformed") from None
        return claims


def require_aal2(claims: dict) -> dict:
    """`claims` when the session behind them passed MFA (`aal2`); Refused with the `aal` found otherwise."""
    if claims.get("aal") != "aal2":
        raise Refused(str(claims.get("aal") or "no_aal"))
    return claims


def signed_in_at(claims: dict) -> int:
    """When the owner last authenticated: the latest `amr` timestamp (unix seconds), 0 when there is none."""
    timestamps = (e.get("timestamp") for e in claims.get("amr") or [] if isinstance(e, dict))
    numbers = (t for t in timestamps if isinstance(t, int | float) and not isinstance(t, bool))
    return max((int(t) for t in numbers if t), default=0)
