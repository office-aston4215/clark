"""The conversation state and the voice-report device choice. Pure: no I/O, the clock is passed
in."""

import uuid
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Literal

from clark.kernel.voice_gate import connected, in_use, with_the_owner

CONVERSATION_SILENCE_SECONDS = 30  # D-BJ: nobody spoke, Core idle, Clark quiet
_OLDEST = datetime.min.replace(tzinfo=UTC)


class Conversations:
    def __init__(self) -> None:
        self.current: tuple[str, str] | None = None  # (conversation_id, device_id)
        self._busy = {"owner": False, "core": False, "clark": False}
        self._quiet_since: datetime | None = None  # the silence clock: restarts at activity and at a call's nudge
        self.silent_since: datetime | None = None  # when nobody last spoke (owner or Clark); None while one speaks
        self.call = False
        self._limit: float = CONVERSATION_SILENCE_SECONDS

    def open(
        self,
        device_id: str,
        now: datetime,
        conversation_id: str | None = None,
        call: bool = False,
        silence_seconds: float = CONVERSATION_SILENCE_SECONDS,
    ) -> str:
        """Open on `device_id` (as `conversation_id`, else a new id); one conversation at a time, so an open one is
        replaced (moved). Core's turn is Core's, not the conversation's: it carries over (D-BJ). A `call` is never
        closed by silence: it nudges after `silence_seconds`."""
        self.current = (conversation_id or str(uuid.uuid4()), device_id)
        self.call, self._limit = call, silence_seconds if call else CONVERSATION_SILENCE_SECONDS
        self._busy.update(owner=False, clark=False)
        self._quiet_since = None if self._busy["core"] else now
        self.silent_since = now
        return self.current[0]

    def close(self) -> None:
        self.current = None
        self._quiet_since = self.silent_since = None

    def _set(self, who: str, on: bool, now: datetime) -> None:
        was_busy, was_speaking = any(self._busy.values()), self._speaking()
        self._busy[who] = on
        # Off while any one is on; restarts only on the busy -> quiet change, not on a repeated "off".
        if any(self._busy.values()):
            self._quiet_since = None
        elif was_busy:
            self._quiet_since = now
        # The silence a nudge reports: only speech ends it, not Core running quietly.
        if self._speaking():
            self.silent_since = None
        elif was_speaking:
            self.silent_since = now

    def _speaking(self) -> bool:
        return self._busy["owner"] or self._busy["clark"]

    def owner_speaking(self, on: bool, now: datetime) -> None:
        self._set("owner", on, now)

    def core_running(self, on: bool, now: datetime) -> None:
        self._set("core", on, now)

    def clark_speaking(self, on: bool, now: datetime) -> None:
        self._set("clark", on, now)

    def due(self, now: datetime) -> Literal["close", "nudge"] | None:
        """After a silence period: "close", or for a call "nudge" (once: the clock restarts at it)."""
        if (
            self.current is None
            or self._quiet_since is None
            or now - self._quiet_since < timedelta(seconds=self._limit)
        ):
            return None
        if not self.call:
            return "close"
        self._quiet_since = now
        return "nudge"


def report_device(devices: list[dict], last_used: Mapping[str, datetime | None], relayed=None) -> str | None:
    """The device a voice report goes to (D-BN), the most recently used of: the connected devices with earphones, else
    the connected phones, else every connected device. `last_used[id]` = the newest of the device's `state_at` and its
    last conversation's `opened_at`. Never one known to be elsewhere than a worn watch. `relayed`: the ids `voice` can
    reach (None = all); a watch it cannot reach still says where the owner is."""
    live = with_the_owner([d for d in devices if connected(d)])
    live = [d for d in live if relayed is None or d["id"] in relayed]
    live = [d for d in live if d["earphones"]] or [d for d in live if d["platform"] == "android"] or live
    if not live:
        return None
    return max(live, key=lambda d: last_used.get(d["id"]) or _OLDEST)["id"]  # missing or None ranks oldest


def talk_device(
    asker: dict,
    devices: list[dict],
    last_used: Mapping[str, datetime | None],
    now: datetime,
    deaf: Collection[str] = (),
) -> str:
    """The device a talk opened (or a call answered) on `asker` is heard on: a watch without earphones of its own gives
    it to the connected device with earphones, the most recently used; a PC only while in use, since a headset on an
    empty desk is on nobody's ears, and never a device known to be elsewhere than the worn watch. `deaf`: devices
    passed over (their microphone just failed, or `voice` cannot reach them)."""
    if asker["platform"] != "wear" or asker["earphones"]:
        return asker["id"]
    ears = [
        d
        for d in with_the_owner([d for d in devices if connected(d)])
        if d["id"] != asker["id"]
        and d["id"] not in deaf
        and d["earphones"]
        and (d["platform"] != "windows" or in_use(d, now) is True)
    ]
    return max(ears, key=lambda d: last_used.get(d["id"]) or _OLDEST)["id"] if ears else asker["id"]
