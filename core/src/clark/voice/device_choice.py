"""Which device a talk or a voice report is heard on (D-BN): the device and conversation rows read
for the rules of `conversation.talk_device` and `report_device`, and the devices whose microphone just failed."""

import asyncio
from collections.abc import Callable, Collection
from datetime import datetime, timedelta

from clark.kernel import voice_gate
from clark.voice.conversation import report_device, talk_device

DEAF_SECONDS = 600  # a device whose microphone failed a moved talk is passed over this long


class DeviceChoice:
    def __init__(self, db, clock: Callable[[], datetime], linked: Collection[str]):
        self.db, self.clock = db, clock
        self.linked = linked  # the ids of the devices connected to `voice`, live
        self.deaf: dict[str, datetime] = {}  # device id -> when a talk moved there found no microphone

    async def for_talk(self, device_id: str) -> str:
        """Where a talk asked for on `device_id` is heard (`talk_device`). Only a watch without earphones has every
        device and conversation read for it."""
        rows = await self.db.select("devices", id=device_id)
        if not rows or rows[0]["platform"] != "wear" or rows[0]["earphones"]:
            return device_id
        devices, last_used = await self.used()
        now = self.clock()
        deaf = {i for i, at in self.deaf.items() if now - at < timedelta(seconds=DEAF_SECONDS)}
        return talk_device(
            rows[0], devices, last_used, now, deaf | {d["id"] for d in devices if d["id"] not in self.linked}
        )

    async def for_report(self) -> str | None:
        """The device a voice report goes to (D-BN), among those connected to `voice`: a row that says connected
        without a relay here (reconnecting, or stale) is passed over for the next choice."""
        devices, last_used = await self.used()
        return report_device(devices, last_used, self.linked)

    async def used(self) -> tuple[list[dict], dict[str, datetime]]:
        """Every device, and when each was last used."""
        # ponytail: every conversation row is read for the newest per device; a grouped query if the table grows big
        rows, home, conversations = await asyncio.gather(
            self.db.select("devices"),
            self.db.setting("notify.home"),
            self.db.select("conversations", columns="device_id,opened_at"),
        )
        devices = voice_gate.placed(rows, home)
        last_used: dict[str, datetime] = {
            d["id"]: datetime.fromisoformat(d["state_at"]) for d in devices if d.get("state_at")
        }
        for c in conversations:
            at = datetime.fromisoformat(c["opened_at"])
            if c["device_id"] and at > last_used.get(c["device_id"], at):
                last_used[c["device_id"]] = at
        return devices, last_used
