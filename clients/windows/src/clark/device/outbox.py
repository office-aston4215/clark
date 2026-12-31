"""The device app's persistent queue of numbered messages (taps) that wait for device-link's `ack`.

One JSON file: `{"queue": uuid, "next": int, "items": [json text, ...], "main": str}`; `main` is the Main PC and account
they are for. The queue id survives a restart, so device-link keeps its `last_seq` and does not replay what it already
acked; a missing or unreadable file starts a new queue (device-link then restarts its count). Every write is a temp file
in the same folder plus `os.replace`: a crash leaves the old file whole. A failed write is logged and kept in memory;
the next write tries again. A `file_result` (it carries file contents) is kept in memory only, never on disk:
it is sent, acked and resent after a drop, but not after a restart."""

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel

from clark.common.config import current
from clark.common.runtime import DATA_ROOT

log = logging.getLogger("clark.device")

OUTBOX_PATH = DATA_ROOT / "device" / "outbox.json"


class Outbox:
    def __init__(self, path: Path):
        self.path = path
        self.main: str | None = None  # None: a file from before it was kept
        self.queue, self.next, self._items = self._read()

    def _read(self) -> tuple[UUID, int, list[str]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return uuid4(), 1, []
        except (OSError, ValueError):  # unreadable, or not UTF-8
            log.warning("%s cannot be read; starting a new queue", self.path)
            return uuid4(), 1, []
        try:
            data = json.loads(raw)
            items = data["items"]
            if not (
                isinstance(items, list) and all(isinstance(i, str) for i in items) and isinstance(data["next"], int)
            ):
                raise TypeError
            self.main = current(data["main"]) if data.get("main") else None
            # `read` left the protocol with version 9: device-link would close on it, and it would be sent again for
            # ever.
            return UUID(data["queue"]), data["next"], [i for i in items if json.loads(i).get("type") != "read"]
        except (ValueError, TypeError, KeyError, AttributeError):  # damaged: its content is never logged
            log.warning("%s is unreadable; starting a new queue", self.path)
            return uuid4(), 1, []

    def serve(self, main: str) -> None:
        """What waits goes to `main` only: another one than before starts a new queue. The numbers go on, so a late ack
        of the old one matches no new message."""
        if main == self.main:
            return
        if self.main is not None:
            self.queue, self._items = uuid4(), []
        self.main = main
        self._write()

    def add(self, make: Callable[[int], BaseModel]) -> None:
        self._items.append(make(self.next).model_dump_json())
        self.next += 1
        self._write()

    def acked(self, seq: int) -> None:
        kept = [i for i in self._items if json.loads(i)["seq"] > seq]
        if len(kept) != len(self._items):
            self._items = kept
            self._write()

    def items(self) -> list[str]:
        return list(self._items)

    def _write(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "queue": str(self.queue),
                            "next": self.next,
                            "main": self.main,
                            "items": [i for i in self._items if json.loads(i).get("type") != "file_result"],
                        }
                    )
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as e:  # best effort: memory stays right, the next write tries again
            log.warning("the outbox was not saved: %r", e)
