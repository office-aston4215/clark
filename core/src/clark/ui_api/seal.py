"""The Main Computer's seal key (D-FA): apps seal secret values to its public key, so the Cloudflare edge never sees
them. The private key stays in keyring clark.core/ui.seal; it never leaves this computer."""

import base64

import keyring
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from clark.common.config import KEYRING_SERVICE
from clark.protocol import seal

ENTRY = "ui.seal"


def public_key(get=keyring.get_password, set_=keyring.set_password) -> str:
    """The base64 public key apps seal to; the key pair is made on first use."""
    raw = get(KEYRING_SERVICE, ENTRY)
    if raw is None:
        raw = base64.b64encode(seal.private_raw(X25519PrivateKey.generate())).decode()
        set_(KEYRING_SERVICE, ENTRY, raw)
    return seal.public_of(base64.b64decode(raw))


def opened(sealed: str, get=keyring.get_password) -> str:
    """A value an app sealed to this computer's key; `seal.Unsealable` when it is not one."""
    raw = get(KEYRING_SERVICE, ENTRY)
    if raw is None:
        raise seal.Unsealable("this computer has no seal key yet")
    return seal.unseal(base64.b64decode(raw), sealed)
