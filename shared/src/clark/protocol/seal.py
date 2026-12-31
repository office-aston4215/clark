"""Sealed values between the UI apps and ui-api (D-FA): a secret crosses the
Cloudflare edge only sealed to one X25519 key. A sealed value is base64 of `ephemeral public key (32) | nonce (12) |
AES-256-GCM ciphertext and tag`, the AES key HKDF-SHA256 of the X25519 shared secret with `INFO | ephemeral public
key | recipient public key` as info and no salt. The Kotlin side (`Seal.kt`) is checked against `vectors()`."""

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

INFO = b"clark ui seal v1"


class Unsealable(ValueError):
    """Not a value sealed to this key (wrong key, cut or altered)."""


def _raw(public: X25519PublicKey) -> bytes:
    return public.public_bytes(Encoding.Raw, PublicFormat.Raw)


def _key(shared: bytes, ephemeral: bytes, recipient: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, None, INFO + ephemeral + recipient).derive(shared)


def private_raw(key: X25519PrivateKey) -> bytes:
    return key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())


def public_of(private: bytes) -> str:
    return base64.b64encode(_raw(X25519PrivateKey.from_private_bytes(private).public_key())).decode()


def seal(recipient: str, text: str, *, ephemeral: bytes | None = None, nonce: bytes | None = None) -> str:
    """`text` sealed to the base64 X25519 public key `recipient`. `ephemeral` and `nonce` are for test vectors only."""
    to = base64.b64decode(recipient)
    mine = X25519PrivateKey.from_private_bytes(ephemeral) if ephemeral else X25519PrivateKey.generate()
    eph = _raw(mine.public_key())
    nonce = nonce or os.urandom(12)
    key = _key(mine.exchange(X25519PublicKey.from_public_bytes(to)), eph, to)
    return base64.b64encode(eph + nonce + AESGCM(key).encrypt(nonce, text.encode(), None)).decode()


def unseal(private: bytes, sealed: str) -> str:
    try:
        raw = base64.b64decode(sealed, validate=True)
        key = X25519PrivateKey.from_private_bytes(private)
        eph, nonce, body = raw[:32], raw[32:44], raw[44:]
        aes = _key(key.exchange(X25519PublicKey.from_public_bytes(eph)), eph, _raw(key.public_key()))
        return AESGCM(aes).decrypt(nonce, body, None).decode()
    except (ValueError, binascii.Error, InvalidTag):  # every failure is the same answer: nothing about the value leaks
        raise Unsealable("the value is not sealed to this key") from None


def vectors() -> dict:
    """Fixed keys and nonce: the Kotlin test seals the same text and must get the same bytes, and opens these."""
    recipient = bytes(range(1, 33))
    ephemeral = bytes(range(33, 65))
    nonce = bytes(range(65, 77))
    text = "not a secret: 키 ✓"
    return {
        "recipient_private": base64.b64encode(recipient).decode(),
        "recipient_public": public_of(recipient),
        "ephemeral_private": base64.b64encode(ephemeral).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "text": text,
        "sealed": seal(public_of(recipient), text, ephemeral=ephemeral, nonce=nonce),
    }
