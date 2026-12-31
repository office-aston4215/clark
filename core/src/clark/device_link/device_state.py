"""A connected device's reported state: the row update with the owner's take-back hold, the device
triggers it fires, and `in_use` with the timer that notices the owner's input getting too old (D-J). `Link` calls
`joined`, `changed` and `left`; nothing here knows about sockets."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from clark.common.text import PACKAGE, printable
from clark.kernel.events import emit
from clark.kernel.voice_gate import IN_USE_WINDOW, _instant, in_use
from clark.protocol.contracts import State
from clark.protocol.device_endpoints import TAKEBACK_IDLE_SECONDS

log = logging.getLogger("clark.device_link")

# a screen-off or lock reported this soon after a take-back is the take-back's own (the side key)
TAKEBACK_SETTLE_SECONDS = 10
INPUT_FUTURE_SKEW_SECONDS = 5  # a `last_input_at` further ahead of this PC's clock is ignored (a wrong device clock)


def fires(spec: dict, old, new) -> bool:
    """Whether one field's change from `old` to `new` fires a trigger with this spec. A battery trigger fires on the
    crossing only, never on readings that stay past the threshold; a text value is compared ignoring case."""
    if "on" in spec:  # a place, its name exact: never from an unknown old place (the baseline, D-AR)
        name = spec["value"]
        return old is not None and ((new == name != old) if spec["on"] == "enter" else (old == name != new))
    if "below" in spec:
        return old is not None and old >= spec["below"] > new
    if "above" in spec:
        return old is not None and old <= spec["above"] < new
    if "value" not in spec:
        return True
    if isinstance(new, str):
        return new.lower() == str(spec["value"]).lower()
    return spec["value"] == new


def in_hours(spec: dict, at: str) -> bool:
    """Whether `at` lies in a place trigger's hours, the end left out; an end before the start is the next day's."""
    if "between" not in spec:
        return True
    start, end = spec["between"]
    clock = f"{datetime.fromisoformat(at).astimezone(ZoneInfo(spec['timezone'])):%H:%M}"
    return start <= clock < end if start < end else clock >= start or clock < end


class DeviceState:
    def __init__(self, db, connected: Callable[[str], bool]):
        self.db = db
        self.connected = connected  # whether a device id still has a connection (`Link.devices`)
        self.in_use: dict[str, bool | None] = {}  # a connected device id -> the last `in_use` computed for it
        self.timers: dict[str, asyncio.TimerHandle] = {}  # a connected device id -> its `in_use` re-evaluation
        self.tasks: set[asyncio.Task] = set()

    async def joined(self, row: dict) -> None:
        """A connection's first `in_use` is only a baseline: it fires nothing."""
        self.in_use.pop(row["id"], None)
        await self._flip(row, "")

    def left(self, device_id: str) -> None:
        """The device's last connection ended: its `in_use` is no longer evaluated."""
        self.in_use.pop(device_id, None)
        if (timer := self.timers.pop(device_id, None)) is not None:
            timer.cancel()

    async def changed(self, device_id: str, message: State) -> bool:
        """A state message: the changed fields are written with the take-back hold, their triggers fire, `in_use` is
        recomputed. False when the device's row is gone (removed just now)."""
        rows = await self.db.select("devices", id=device_id)
        if not rows:
            return False
        current = rows[0]
        # `last_input_at` is a datetime here and text in the row: compared as instants, so the same value is not written
        # again.
        stored = {f: datetime.fromisoformat(v) if f == "last_input_at" and v else v for f, v in current.items()}
        changed = {f: v for f, v in message.model_dump(exclude_none=True, exclude={"type"}).items() if stored[f] != v}
        if not changed:
            return True
        hold = {}  # the owner's take-back hold
        now = datetime.now(UTC)
        if (until := current.get("owner_until")) and (until := datetime.fromisoformat(until)) > now:
            # The owner's use ends with the screen off or locked. Not with the side key's own screen-off, whose report
            # may come after the hold; one set after the read above stays for the same reason. A watch darkens by itself
            # seconds after the touch that stopped Clark: only its lock counts.
            since = current.get("owner_since")
            settled = not since or now - datetime.fromisoformat(since) > timedelta(seconds=TAKEBACK_SETTLE_SECONDS)
            dark = message.screen_on is False and current["platform"] != "wear"
            # Only a running hold moves, only later, never past this PC's now + 180 s: the device's clock decides
            # nothing
            seen = changed.get("last_input_at")
            if settled and (dark or message.locked is True):
                hold = {"owner_until": None}
            elif seen is not None and seen <= now + timedelta(seconds=INPUT_FUTURE_SKEW_SECONDS):
                moved = min(seen, now) + timedelta(seconds=TAKEBACK_IDLE_SECONDS)
                if moved > until:
                    hold = {"owner_until": moved.isoformat()}
        (row,) = await self.db.update("devices", {**changed, **hold, "state_at": "now"}, id=device_id)
        triggers = await self.db.select("triggers", kind="device", enabled=True)
        for field, value in changed.items():
            if field == "worn" and stored[field] is None:
                continue  # the first word of a connection is the baseline (D-AR)
            await self._fire(triggers, row, field, stored[field], value, row["state_at"])
        await self._flip(row, row["state_at"], triggers)
        return True

    async def _fire(self, triggers: list[dict], row: dict, field: str, old, new, at: str) -> None:
        for trigger in triggers:
            spec = trigger["spec"]
            if spec["field"] != field or spec.get("device", row["id"]) != row["id"] or not fires(spec, old, new):
                continue
            if not in_hours(spec, at):
                continue
            # Clark's own text from typed fields: the device's name never reaches the Agent (D-AG).
            if field == "place":  # the owner's own place name, never coordinates
                verb = "entered" if spec["on"] == "enter" else "left"
                await emit(
                    self.db,
                    trigger,
                    dedup=f"{row['id']}:place:{spec['on']}:{at}",
                    body=f"Device {row['platform']} {row['id']}: {verb} place {printable(spec['value'], newlines=False)}",
                    payload={"device_id": row["id"], "field": field, "value": new, "on": spec["on"]},
                )
                continue
            shown = str(new).lower() if isinstance(new, bool) else printable(str(new), newlines=False)
            if field == "foreground_app" and not PACKAGE.fullmatch(str(new)):  # a file name is the device's text
                shown = "an app"
            await emit(
                self.db,
                trigger,
                dedup=f"{row['id']}:{field}:{at}",
                body=f"Device {row['platform']} {row['id']}: {field} is now {shown}",
                payload={"device_id": row["id"], "field": field, "value": new},
            )

    async def _flip(self, row: dict, at: str, triggers: list[dict] | None = None) -> None:
        """Recomputes `in_use` from the row, fires its triggers on a flip (the first value of a connection is only a
        baseline, D-AR) and arms the timer for the moment the owner's input gets too old."""
        device_id = row["id"]
        old, new = self.in_use.get(device_id), in_use(row, datetime.now(UTC))
        if old is not None and new is not None and old != new:
            found = triggers if triggers is not None else await self.db.select("triggers", kind="device", enabled=True)
            await self._fire(found, row, "in_use", old, new, at)  # a failure leaves `old`: the next evaluation retries
        if not self.connected(device_id):  # the last connection ended meanwhile
            return
        self.in_use[device_id] = new
        if (timer := self.timers.pop(device_id, None)) is not None:
            timer.cancel()
        if (last := _instant(row.get("last_input_at"))) is not None and new is True:  # input ages with no message
            expiry = last + IN_USE_WINDOW  # from the device: this timer is what notices
            self.timers[device_id] = asyncio.get_running_loop().call_later(
                max(0.0, (expiry - datetime.now(UTC)).total_seconds()), self._aged, device_id, expiry.isoformat()
            )

    def _aged(self, device_id: str, expiry: str) -> None:
        task = asyncio.create_task(self._reevaluate(device_id, expiry))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _reevaluate(self, device_id: str, expiry: str) -> None:
        """The timer's callback: one select, then the same as after a state message. A failure is logged; the next
        state message or timer recomputes."""
        try:
            rows = await self.db.select("devices", id=device_id)
            if rows and device_id in self.in_use:  # a disconnected device's `in_use` is not evaluated
                await self._flip(rows[0], expiry)
        except Exception:
            log.exception("device %s: in_use re-evaluation failed", device_id)
