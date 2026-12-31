"""The device app's persistent queue: numbering, ack trimming, restart and a damaged or half-written file."""

import json
import logging
import os

from pydantic import BaseModel

from clark.device.outbox import Outbox


class M(BaseModel):
    seq: int


def add(box: Outbox, n: int = 1) -> None:
    for _ in range(n):
        box.add(lambda seq: M(seq=seq))


def seqs(box: Outbox) -> list[int]:
    return [json.loads(i)["seq"] for i in box.items()]


def test_items_survive_reopen(tmp_path):
    box = Outbox(tmp_path / "o.json")
    add(box, 2)
    again = Outbox(tmp_path / "o.json")
    assert seqs(again) == [1, 2] and again.queue == box.queue


def test_seq_continues_after_reopen(tmp_path):
    box = Outbox(tmp_path / "o.json")
    add(box, 2)
    box.acked(2)
    again = Outbox(tmp_path / "o.json")
    add(again)
    assert seqs(again) == [3]  # never 1 again: device-link would drop it as already acked


def test_ack_trims_and_persists(tmp_path):
    box = Outbox(tmp_path / "o.json")
    add(box, 3)
    box.acked(2)
    assert seqs(box) == [3] and seqs(Outbox(tmp_path / "o.json")) == [3]
    box.acked(9)
    assert seqs(Outbox(tmp_path / "o.json")) == []


def test_unreadable_file_starts_new_queue(tmp_path, caplog):
    path = tmp_path / "o.json"
    path.write_text("secret-not-json", encoding="utf-8")
    old = Outbox(tmp_path / "none.json")
    with caplog.at_level(logging.WARNING, logger="clark.device"):
        box = Outbox(path)
    assert box.items() == [] and box.next == 1 and box.queue != old.queue
    assert len(caplog.records) == 1 and "secret" not in caplog.text
    path.write_text(json.dumps({"queue": "not-a-uuid", "next": 1, "items": []}), encoding="utf-8")
    assert Outbox(path).next == 1


def test_write_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "o.json"
    box = Outbox(path)
    add(box)

    def broken(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", broken)
        add(box)  # logged, kept in memory
        assert seqs(Outbox(path)) == [1] and seqs(box) == [1, 2]  # the old file is whole
    add(box)
    assert seqs(Outbox(path)) == [1, 2, 3]  # the next write catches up


def test_broken_file_shapes_start_new_queue(tmp_path, caplog):
    path = tmp_path / "o.json"
    for raw in (b"\xff\xfe\x00bad", b"[]", b'"text"', b'{"queue": null, "next": 1, "items": []}'):
        path.write_bytes(raw)
        with caplog.at_level(logging.WARNING, logger="clark.device"):
            box = Outbox(path)
        assert box.items() == [] and box.next == 1
    assert len(caplog.records) == 4


def test_a_queued_message_that_no_longer_exists_is_dropped(tmp_path):
    """device-link closes a connection on an unknown message; one kept here would be sent again for ever."""
    path = tmp_path / "o.json"
    items = [
        json.dumps({"type": "read", "seq": 1, "through": "2026-12-09T08:30:00Z"}),
        json.dumps({"type": "read_critical", "seq": 2}),
    ]
    path.write_text(json.dumps({"queue": "7d1c3b0e-0000-4000-8000-000000000001", "next": 3, "items": items}))
    assert seqs(Outbox(path)) == [2]


def test_the_main_pcs_new_address_keeps_the_queue(tmp_path):
    box = Outbox(tmp_path / "o.json")
    box.serve("me wss://clark-api.aston4215.com/devices")
    add(box, 2)
    again = Outbox(tmp_path / "o.json")
    again.serve("me wss://clark.aston4215.com/devices")
    assert seqs(again) == [1, 2] and again.queue == box.queue
    again.serve("me wss://clark.aston4215.com/abcdefghij/devices")  # another person's
    assert seqs(again) == []


def test_another_main_pc_gets_none_of_the_old_queue(tmp_path):
    box = Outbox(tmp_path / "o.json")
    add(box, 2)
    box.serve("me wss://a/devices")  # a file from before the Main PC was kept: its messages stay
    old = box.queue
    assert seqs(box) == [1, 2]
    box = Outbox(tmp_path / "o.json")  # signed in to b while the app was not running
    box.serve("me wss://b/devices")
    add(box)
    box.acked(2)  # a late one, of a
    assert seqs(box) == [3] and box.queue != old
    again = Outbox(tmp_path / "o.json")
    again.serve("me wss://b/devices")
    assert seqs(again) == [3] and again.queue == box.queue
