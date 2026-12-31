"""The encrypted backup file: AES-256-GCM in 4 MiB records, header authenticated, truncation detected.

    b"CLARKBK1" | u32 n, n bytes of JSON header | 8 random bytes P (nonce prefix)
    then per record i: u32 L, AESGCM(key).encrypt(P + u32(i), chunk_i, aad = header + u32(i) + final_flag)

Record 0 holds the keyring entries and is never the final one; the records after it hold the data.
The last record has final_flag 1 and every other 0, so a file cut at a record boundary fails its tag too.
"""

import base64
import json
import os
import secrets
from typing import IO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"CLARKBK1"
FORMAT = 2  # 2: record 0 holds the keyring entries
CHUNK_BYTES = 4 * 1024 * 1024
TAG_BYTES = 16
KEY_BYTES = 32
MAX_HEADER_BYTES = 1024 * 1024  # a damaged length must not allocate gigabytes


class BackupError(Exception):
    """A backup that cannot be made, read or trusted. The message never holds the key."""


def key_to_text(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode()


def new_key_text() -> str:
    return key_to_text(secrets.token_bytes(KEY_BYTES))


def key_from_text(text: str) -> bytes:
    """The 32 key bytes from their URL-safe base64 (padding optional); BackupError for anything else."""
    text = text.strip()
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        key = b""
    if len(key) != KEY_BYTES:
        raise BackupError(f"The backup key must be {KEY_BYTES} bytes as URL-safe base64.")
    return key


def _u32(n: int) -> bytes:
    return n.to_bytes(4, "big")


def _read(src: IO[bytes], n: int) -> bytes:
    """Up to n bytes, fewer only at the end of the stream (a pipe may return short reads)."""
    parts, left = [], n
    while left:
        part = src.read(left)
        if not part:
            break
        parts.append(part)
        left -= len(part)
    return b"".join(parts)


def _read_head(src: IO[bytes]) -> tuple[bytes, dict]:
    if _read(src, len(MAGIC)) != MAGIC:
        raise BackupError("This is not a Clark backup file.")
    size = int.from_bytes(_read(src, 4), "big")
    if not 0 < size <= MAX_HEADER_BYTES:
        raise BackupError("The backup header is damaged.")
    raw = _read(src, size)
    try:
        header = json.loads(raw)
    except ValueError:
        raise BackupError("The backup header is damaged.") from None
    if len(raw) != size or not isinstance(header, dict) or header.get("format") != FORMAT:
        raise BackupError("The backup header is damaged or of an unknown format.")
    return raw, header


def read_header(src: IO[bytes]) -> dict:
    """The header, readable without the key and not yet authenticated (`decrypt` authenticates it)."""
    return _read_head(src)[1]


def _aesgcm(key: bytes) -> AESGCM:
    if len(key) != KEY_BYTES:
        raise BackupError(f"The backup key must be {KEY_BYTES} bytes.")
    return AESGCM(key)


def encrypt(key: bytes, header: dict, entries: bytes, src: IO[bytes], dst: IO[bytes]) -> None:
    """`entries` (record 0) and then `src`'s data."""
    aes = _aesgcm(key)
    if len(entries) > CHUNK_BYTES:
        raise BackupError("The keyring entries do not fit in one backup record.")
    head = json.dumps(header, sort_keys=True).encode()
    prefix = os.urandom(8)
    dst.write(MAGIC + _u32(len(head)) + head + prefix)
    chunk, i = entries, 0
    while True:
        ahead = _read(src, CHUNK_BYTES)  # one chunk ahead: the record before the end of the data is the final one
        final = i > 0 and not ahead
        sealed = aes.encrypt(prefix + _u32(i), chunk, head + _u32(i) + bytes([final]))
        dst.write(_u32(len(sealed)) + sealed)
        if final:
            return
        chunk, i = ahead, i + 1


def decrypt(key: bytes, src: IO[bytes], dst: IO[bytes] | None) -> tuple[dict, bytes]:
    """Writes the plain data to `dst` (None: only verify) and returns the header and the keyring entries (record 0).
    A record is written only after its tag held; a file is whole only when its final record is reached, so read it all
    before trusting `dst`'s data or the entries."""
    aes = _aesgcm(key)
    head, header = _read_head(src)
    prefix = _read(src, 8)
    if len(prefix) != 8:
        raise BackupError("The backup file is truncated.")
    length_bytes, i, entries = _read(src, 4), 0, b""
    while True:
        if len(length_bytes) != 4:
            raise BackupError("The backup file is truncated.")
        length = int.from_bytes(length_bytes, "big")
        if not TAG_BYTES <= length <= CHUNK_BYTES + TAG_BYTES:
            raise BackupError("The backup file is damaged.")
        sealed = _read(src, length)
        length_bytes = _read(src, 4)
        if len(sealed) != length:
            raise BackupError("The backup file is truncated.")
        final = not length_bytes  # nothing follows: this must be the record flagged final
        try:
            plain = aes.decrypt(prefix + _u32(i), sealed, head + _u32(i) + bytes([final]))
        except InvalidTag:
            raise BackupError("The backup file is damaged, cut short, or the key is not its key.") from None
        if i == 0:  # sealed as not final: a file cut after it failed its tag above
            entries = plain
        elif dst is not None:
            dst.write(plain)
        if final:
            return header, entries
        i += 1
