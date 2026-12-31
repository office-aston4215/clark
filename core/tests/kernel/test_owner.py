"""The owner check without a database: who is refused and with which close code."""

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from clark.common import hosted
from clark.kernel import owner
from clark.protocol.contracts import EXPIRED, REFUSED, SIGNED_OUT

KEY = ec.generate_private_key(ec.SECP256R1())
OWNER = str(uuid.uuid4())
AUTH = {"url": "https://example.supabase.co", "owner_user_id": OWNER}


class FakeJwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": KEY.public_key()})()


def verifier(url):
    return hosted.Verifier(url, jwks=FakeJwks())


def token(sub=OWNER, exp=3600) -> str:
    claims = {
        "sub": sub,
        "aud": "authenticated",
        "aal": "aal2",
        "exp": int(time.time()) + exp,
        "amr": [{"method": "totp", "timestamp": int(time.time())}],
    }
    return jwt.encode(claims, KEY, algorithm="ES256", headers={"kid": "k1"})


async def test_the_owner_passes():
    assert (await owner.claims(AUTH, verifier, token()))["sub"] == OWNER


async def test_another_user_is_refused_as_signed_out():
    with pytest.raises(owner.Refused) as e:
        await owner.claims(AUTH, verifier, token(sub=str(uuid.uuid4())))
    assert (e.value.code, e.value.reason) == (REFUSED, SIGNED_OUT[1])


async def test_an_expired_token_closes_as_expired():
    with pytest.raises(owner.Refused) as e:
        await owner.claims(AUTH, verifier, token(exp=-hosted.LEEWAY_SECONDS - 60))
    assert e.value.code == EXPIRED


async def test_no_owner_set_refuses_everyone():
    with pytest.raises(owner.Refused) as e:
        await owner.claims({**AUTH, "owner_user_id": None}, verifier, token())
    assert e.value.code == REFUSED
