import io
import os

import pytest

from clark.backup.crypt import CHUNK_BYTES, BackupError, decrypt, encrypt, read_header

HEADER = {"format": 2, "migration": "20261210180100", "created_at": "2026-12-11T04:00:00+00:00", "mode": "local"}
ENTRIES = b'{"key.k1": "test-value"}'


def sealed(data: bytes, key: bytes) -> bytes:
    out = io.BytesIO()
    encrypt(key, HEADER, ENTRIES, io.BytesIO(data), out)
    return out.getvalue()


def records(blob: bytes) -> list[tuple[int, int]]:
    """(length, offset) of each record after the magic, header and nonce prefix."""
    pos = 8 + 4 + int.from_bytes(blob[8:12], "big") + 8
    found = []
    while pos < len(blob):
        length = int.from_bytes(blob[pos : pos + 4], "big")
        found.append((length, pos + 4))
        pos += 4 + length
    return found


def test_round_trip_multi_chunk():
    key, data = os.urandom(32), os.urandom(9 * 1024 * 1024)
    blob = sealed(data, key)
    lengths = [len(ENTRIES) + 16, CHUNK_BYTES + 16, CHUNK_BYTES + 16, 1024 * 1024 + 16]
    assert [length for length, _ in records(blob)] == lengths
    assert ENTRIES not in blob
    out = io.BytesIO()
    assert decrypt(key, io.BytesIO(blob), out) == (HEADER, ENTRIES)
    assert out.getvalue() == data
    assert decrypt(key, io.BytesIO(blob), None) == (HEADER, ENTRIES)  # verify only


def test_empty_data_and_exact_boundary_round_trip():
    key = os.urandom(32)
    for data in (b"", os.urandom(CHUNK_BYTES)):
        out = io.BytesIO()
        decrypt(key, io.BytesIO(sealed(data, key)), out)
        assert out.getvalue() == data


def test_file_cut_after_the_entries_refused():
    key = os.urandom(32)
    blob = sealed(b"data", key)
    _, data_start = records(blob)[1]
    with pytest.raises(BackupError):
        decrypt(key, io.BytesIO(blob[: data_start - 4]), None)


def test_format_1_refused():
    key = os.urandom(32)
    out = io.BytesIO()
    encrypt(key, {**HEADER, "format": 1}, ENTRIES, io.BytesIO(b"data"), out)
    with pytest.raises(BackupError, match="unknown format"):
        decrypt(key, io.BytesIO(out.getvalue()), None)


def test_wrong_key_refused():
    blob = sealed(b"secret", os.urandom(32))
    with pytest.raises(BackupError):
        decrypt(os.urandom(32), io.BytesIO(blob), None)
    with pytest.raises(BackupError):
        decrypt(b"short", io.BytesIO(blob), None)


def test_flipped_byte_refused():
    key = os.urandom(32)
    blob = bytearray(sealed(os.urandom(CHUNK_BYTES + 100), key))
    header_end = 8 + 4 + int.from_bytes(blob[8:12], "big")
    for at in (header_end - 3, header_end + 8 + 4 + 5, len(blob) - 1):  # header, first record, last record's tag
        broken = bytearray(blob)
        broken[at] ^= 1
        with pytest.raises(BackupError):
            decrypt(key, io.BytesIO(bytes(broken)), None)


def test_truncated_file_refused():
    key = os.urandom(32)
    blob = sealed(os.urandom(2 * CHUNK_BYTES + 5), key)
    last_length, last_start = records(blob)[-1]
    first_two = last_start - 4  # the file without its final record: ends cleanly on a record boundary
    for cut in (first_two, last_start + last_length // 2, last_start - 2, 5, len(blob) - 1):
        with pytest.raises(BackupError):
            decrypt(key, io.BytesIO(blob[:cut]), None)


def test_trailing_bytes_after_the_final_record_refused():
    key = os.urandom(32)
    with pytest.raises(BackupError):
        decrypt(key, io.BytesIO(sealed(b"data", key) + b"\x00\x00\x00\x10" + os.urandom(16)), None)


def test_header_readable_without_key():
    blob = sealed(b"data", os.urandom(32))
    assert read_header(io.BytesIO(blob)) == HEADER
    with pytest.raises(BackupError):
        read_header(io.BytesIO(b"NOTABACKUP" + blob))
