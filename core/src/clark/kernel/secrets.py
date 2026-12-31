"""Call-time access to named provider secrets; never cached or logged."""

import keyring

from clark.common.config import KEYRING_SERVICE


def secret(credential: str | None) -> str | None:
    """The credential's secret from Windows Credential Manager, read at call time. Never log it."""
    return keyring.get_password(KEYRING_SERVICE, credential) if credential else None
