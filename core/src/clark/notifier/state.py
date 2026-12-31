"""The notify state and the FCM pushes (D-AX), one loop of the `system` process."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Literal

import keyring

from clark.common.config import KEYRING_SERVICE, PUSH_KEY
from clark.common.text import printable
from clark.external import hub
from clark.kernel import google, proc
from clark.kernel.events import reason
from clark.kernel.live import wake_loop
from clark.kernel.status import UP_SECONDS, core_state
from clark.notifier import calls, fcm, ladder
from clark.protocol.contracts import HANDHELD, NotifyState

log = logging.getLogger("clark.notifier")

Priority = Literal["high", "normal"]
Send = Callable[[str, dict[str, str], Priority], Awaitable[None]]  # (FCM token, data, priority)


def wakes(payload: dict) -> bool:
    """Whether a message_content change is worth a pass: a streamed write (each chunk is an UPDATE) changes nothing the
    notify state counts, so it does not wake. No record (a DELETE, or one Realtime dropped) or an unknown shape
    wakes."""
    data = payload.get("data") or {}
    record = data.get("record")
    return not (data.get("type") in ("INSERT", "UPDATE") and record and record.get("streaming"))


# what `devices` is read for
DEVICE_READS = (
    "connected_at",
    "disconnected_at",
    "earphones",
    "at_home",
    "place",
    "worn",
    "fcm_token",
    "platform",
)


def devices_wake():
    """A `wake_if` for the `devices` watch that keeps the last record seen of each device and wakes only when a field
    the notifier reads changed: a device reporting its foreground app, battery or queue position changes nothing the
    notify state or a push shows. A DELETE or an unknown shape wakes."""
    seen: dict[str, tuple] = {}

    def wake(payload: dict) -> bool:
        data = payload.get("data") or {}
        record = data.get("record")
        if data.get("type") not in ("INSERT", "UPDATE") or not record or "id" not in record:
            return True
        mine = tuple(record.get(k) for k in DEVICE_READS)
        if seen.get(record["id"]) == mine:
            return False
        seen[record["id"]] = mine
        return True

    return wake


def push_data(state: dict) -> dict[str, str]:
    """What the push carries: counts and ids only, no free text (the phone gets the texts over the socket)."""
    last = state["critical"][-1] if state["critical"] else None
    call = state.get("call")
    data = {
        "version": state["version"],
        "reports": state["reports"]["count"],
        "reports_through": state["reports"]["through"] or "",
        "high": state["reports"]["high"],
        "critical_id": last["id"] if last else "",
        "core_down": "1" if state["core_down"] else "0",
        "approvals": len(state["approvals"]),
        "stop": "1" if state["stop"] else "0",
        "call_id": call["id"] if call else "",
        "call_state": call["state"] if call else "",
    }
    return {k: str(v) for k, v in data.items()}


def _ringing(state: dict | None) -> str | None:
    call = (state or {}).get("call")
    return call["id"] if call and call["state"] == "ringing" else None


def alerting(old: dict | None, new: dict) -> bool:
    """Whether `new` shows the owner something `old` did not and needs a high-priority push: a new critical report,
    more high reports, more approvals, Core going down, the stop turning on, or a call ringing that `old` did not
    show ringing (a new call or a redial: a sleeping phone must ring). More normal reports alone do not."""
    if _ringing(new) and _ringing(new) != _ringing(old):
        return True
    if old is None:
        return bool(new["reports"]["high"] or new["core_down"] or new["critical"] or new["approvals"] or new["stop"])
    return (
        bool({e["id"] for e in new["critical"]} - {e["id"] for e in old["critical"]})
        or new["reports"]["high"] > old["reports"]["high"]
        or len(new["approvals"]) > len(old["approvals"])
        or (new["core_down"] and not old["core_down"])
        or (new["stop"] and not old["stop"])
    )


def _news(data: dict) -> dict:
    """A state or its push data without `version`: a version bump alone (e.g. `home`, in push data) is no news."""
    return {k: v for k, v in data.items() if k != "version"}


def _as_contract(state: dict, version: int) -> dict:
    """The state in the contract's one serialization, checked. The row, device-link's `notify` and the FCM push then
    carry the same text for an instant (the database writes `+00:00`, the contract `Z`), which the phone compares."""
    return NotifyState.model_validate({**state, "version": version}).model_dump(mode="json")


def _why(e: Exception) -> str:
    return e.reason if isinstance(e, hub.HubError) else reason(e)


async def _by_hub(key: str, token: str, data: dict[str, str], priority: Priority) -> None:
    try:
        await hub.push(key, token, data, priority)
    except hub.HubError as e:
        if e.reason == fcm.UNREGISTERED:
            raise fcm.Unregistered(e.reason, e.status) from None
        raise


class Notifier:
    def __init__(self, db):
        self.db = db
        # device id -> (token, push data without version, state) of its last successful push; empty after a start
        self.pushed: dict[str, tuple[str, dict | None, dict]] = {}
        self.report = proc.OncePerRun()  # an FCM failure is reported to Core once per run of failures
        self.down_since: float | None = None  # time.monotonic() when this process first saw Core down

    async def compute(self) -> dict:
        """The state as the devices should see it (without `version`), read from the tables."""
        core = await self.db.core()
        summary = await self.db.rpc("notify_summary", p_core=core["id"])
        (system,) = await self.db.select("system_state", id=1)
        call = await calls.live(self.db)
        if call and call["state"] == "waiting" and call["dropped"]:
            call = None  # the owner answered it and its link was lost: it rings again, nobody missed it
        return {
            "reports": summary["reports"],
            "critical": summary["critical"],
            "stop": system["emergency_stop"],
            "approvals": await self._approvals(),
            "core_down": await self._core_down(),
            "home": await self.db.setting("notify.home"),
            "places": next(iter(await self.db.select("settings", key="notify.places")), {}).get("value") or [],
            "call": {k: call[k] for k in ("id", "state", "ring_until", "device_id")} if call else None,
        }

    async def _core_down(self) -> bool:
        """Down for UP_SECONDS of this process's own watching: at a start of Clark and after the PC slept, every beat is
        old for a moment, and that must not ring a phone."""
        if (await core_state(self.db))["state"] != "down":
            self.down_since = None
            return False
        if self.down_since is None:
            self.down_since = time.monotonic()
        return time.monotonic() - self.down_since >= UP_SECONDS

    async def _approvals(self) -> list[dict]:
        """Pending approvals, oldest first; the summary is the Agent's text on one line."""
        rows = await self.db.select("approvals", order="created_at", state="pending")
        slugs = {a["id"]: a["slug"] for a in await self.db.select("agents", in_={"id": [r["agent_id"] for r in rows]})}
        return [
            {
                "id": r["id"],
                "agent": slugs[r["agent_id"]],
                "summary": printable(r["summary"], newlines=False),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def run_once(self) -> None:
        """Writes the state when it changed, pushes it, then proves liveness (this is the work path)."""
        row = (await self.db.select("notify_state", id=1))[0]
        # The version continues from the stored row after a restart; it is kept only when the state changed.
        new = _as_contract(await self.compute(), row["state"].get("version", 0) + 1)
        if _news(row["state"]) != _news(new):
            await self.db.update("notify_state", {"state": new, "changed_at": "now"}, id=1)
        else:
            new = row["state"]
        await self.push(new)
        proc.alive("system")  # the work path proves `system` alive

    async def push(self, state: dict) -> None:
        """Sends to each device whose token or push data differs from its last push; high priority only when
        the push shows that device's owner something it has not shown yet."""
        data = push_data(state)
        devices = await self.db.select("devices", order="created_at", in_={"platform": HANDHELD})
        news = _news(data)
        devices = [d for d in devices if d["fcm_token"] and self.pushed.get(d["id"], ())[:2] != (d["fcm_token"], news)]
        if not devices:
            return
        try:
            send = await self.fcm_target()  # read once per pass
        except Exception as e:  # noqa: BLE001 - reported like any other push failure
            failures = [e for _ in devices]
        else:
            results = await asyncio.gather(*(self._push_one(d, data, state, send) for d in devices))
            failures = [e for e in results if e is not None]
        if not failures:
            self.report.ok()
            return
        await self.report.failed(
            lambda: proc.core_error(
                self.db,
                # once, however many devices failed
                f"The notifier cannot send phone notifications ({_why(failures[0])}). "
                + (
                    "Clark's push service refused or did not answer; it is tried again at the next notification."
                    if isinstance(failures[0], hub.HubError)
                    else "Check `fcm` in settings and connect the core Google account with FCM on the Connections page."
                ),
            )
        )

    async def fcm_target(self) -> Send:
        """How a push is sent: with the account of setting `fcm`, else through the hub with this Main PC's push key;
        GoogleError when it has neither."""
        setting = await self.db.setting("fcm")
        if account := setting["account"]:
            return partial(fcm.send, google.api_for(account), setting["project"])
        if key := await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, PUSH_KEY):
            return partial(_by_hub, key)
        raise google.GoogleError("no_fcm_account")

    async def _push_one(self, device: dict, data: dict[str, str], state: dict, send: Send) -> Exception | None:
        """None when sent (or the token was forgotten); else the failure, to be reported by `push`."""
        token = device["fcm_token"]
        last = self.pushed.get(device["id"])
        shown = last[2] if last and last[0] == token else None  # a new token has shown nothing
        priority = "high" if alerting(shown, state) else "normal"
        try:
            await send(token, data, priority)
        except fcm.Unregistered:
            await self.db.update("devices", {"fcm_token": None}, id=device["id"], fcm_token=token)
            log.info("device %s: its FCM token is no longer valid; forgotten", device["id"])
        except Exception as e:  # noqa: BLE001 - one failure never stops the other devices or the state write
            log.warning("FCM push to device %s failed: %s", device["id"], _why(e))
            if last:  # the next pass sends the newer state again; the shown state stays
                self.pushed[device["id"]] = (last[0], None, last[2])
            return e
        else:
            self.pushed[device["id"]] = (token, _news(data), state)
        return None


async def run(db) -> None:
    notifier = Notifier(db)
    closed: set[str] = set()  # report ids the ladder saw waiting at a closed gate (see `ladder.step`)

    async def step() -> datetime | None:
        """One pass; returns when the next is due even when nothing changed: the ladder's or the call's deadline, and at
        the latest one heartbeat on, because a heartbeat that stops wakes nobody."""
        try:
            await notifier.run_once()
        except Exception:  # DB down: the next wake (at least the safety read) tries again
            log.exception("the notifier pass failed")
        # a failed step adds none: no tight retry loop, the next wake tries again
        now, deadlines = (
            datetime.now(UTC),
            [],
        )
        try:
            deadlines.append(await ladder.step(db, now, closed))
        except Exception:
            log.exception("the report ladder pass failed")
        try:
            deadlines.append(await calls.step(db, now))
        except Exception:
            log.exception("the call pass failed")
        return min([d for d in deadlines if d] + [now + timedelta(seconds=proc.HEARTBEAT_SECONDS)])

    watches = [("message_content", None, wakes), ("message_delivery", None, None), ("devices", None, devices_wake())]
    watches += [(t, None, None) for t in ("settings", "system_state", "approvals", "conversations", "events", "calls")]
    await wake_loop(db, watches, step, "the notifier pass")
