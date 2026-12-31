"""The database side of a call's conversation: ending or dropping the call, a silence nudge to Core,
the owner's decline, and what the owner opened a talk about. `Voice` decides when; these write."""

import logging
from collections.abc import Awaitable, Callable

from clark.common.text import printable
from clark.protocol.contracts import About

log = logging.getLogger(__name__)

DROPPED = ("dropped", "mic", "error")  # close reasons that lose the link: the call rings again


class CallRows:
    def __init__(self, db, core: Callable[[], Awaitable[str]]):
        self.db, self.core = db, core  # `core()`: Core's agent id
        self.nudges: dict[str, int] = {}  # call id -> `call_silence` events written (their dedup), across redials
        self.unended: dict[str, tuple[str, str]] = {}  # call id -> (reason, result) whose `call_finish` failed

    async def end(self, call_id: str, reason: str) -> None:
        """The call its conversation was: a link lost (`DROPPED`) rings again at once; otherwise it ends (`moved` and a
        talk end request are the owner's). A failed drop leaves it connected: `drop_strays` drops it at the next read. A
        failed end is kept in `unended` and tried again at every tick; until then `drop_strays` leaves it alone, so a
        hung-up call never rings again."""
        if reason not in DROPPED:
            self.unended[call_id] = (
                reason if reason in ("call_end", "stopped") else "owner",
                "stopped" if reason == "stopped" else "answered",
            )
            try:
                await self.finish()
            except Exception:
                log.exception("call %s not ended (%s)", call_id, reason)
            return
        try:
            await self.db.rpc("call_drop", p_call=call_id)
        except Exception:
            log.exception("call %s not dropped (%s)", call_id, reason)

    async def finish(self) -> None:
        """Each call in `unended` is finished; a failure raises and keeps it and the rest for the next try."""
        for call_id, (ended, result) in list(self.unended.items()):
            await self.db.rpc("call_finish", p_call=call_id, p_reason=ended, p_result=result)
            del self.unended[call_id]

    async def drop_strays(self, open_call: str | None) -> None:
        """A connected call with no conversation here (`voice` restarted, or a write failed) is dropped, so it rings
        again; one whose end is being retried never does."""
        for c in await self.db.select("calls", state="connected"):
            if c["id"] != open_call and c["id"] not in self.unended:
                log.warning("call %s is connected with no conversation here: dropped", c["id"])
                await self.db.rpc("call_drop", p_call=c["id"])

    async def nudge(self, call_id: str, seconds: int) -> None:
        """A long silence on the call: Core is woken to speak, wait, or end it."""
        n = self.nudges[call_id] = self.nudges.get(call_id, 0) + 1
        await self.db.insert_new(
            "events",
            {
                "agent_id": await self.core(),
                "source": "call_silence",
                "payload": {"call": call_id},
                "body": f"Silence on the call for {seconds} seconds. Speak, wait, or end it with call_end.",
                "dedup_key": f"call_silence:{call_id}:{n}",
            },
            "dedup_key",
        )

    async def decline(self, call_id: str) -> None:
        """A decline that wins tells Core when the call was its own (`call_start`): it may leave a [Report]."""
        if not await self.db.rpc("call_decline", p_call=call_id):
            return
        rows = await self.db.select("calls", id=call_id)
        if not rows or rows[0]["origin"] != "core":
            return
        await self.db.insert_new(
            "events",
            {
                "agent_id": await self.core(),
                "source": "call_declined",
                "payload": {"call": call_id},
                "body": f"The owner declined your call. Your reason: {printable(rows[0]['reason'] or 'none', newlines=False)}",
                "dedup_key": f"call_declined:{call_id}",
            },
            "dedup_key",
        )

    async def about(self, conversation_id: str, what: About) -> bool:
        """The owner opened a talk from a critical alarm or a missed call: Core is told, so that it speaks first. A call
        that would ring again ends. False: nothing to tell Core. A ladder call's reports are released as it ends, and
        the ladder has them spoken in the conversation that is open now."""
        if what.kind == "critical":
            rows = await self.db.select("messages", id=str(what.id), label="critical")
            if not rows:
                return False
            body = f"The owner confirmed this critical alarm and opened a talk about it. Speak first, about it:\n{printable(rows[0]['body'])}"
        else:
            rows = await self.db.select("calls", id=str(what.id))
            if not rows:
                return False
            if rows[0]["state"] in ("ringing", "waiting"):
                await self.db.rpc("call_end_request", p_call=rows[0]["id"])
            if rows[0]["origin"] != "core":
                return False
            body = (
                "The owner called you back after a missed call. Speak first, about it. Your reason: "
                f"{printable(rows[0]['reason'] or 'none', newlines=False)}"
            )
        await self.db.insert_new(
            "events",
            {
                "agent_id": await self.core(),
                "source": "talk_about",
                "payload": {"about": what.model_dump(mode="json")},
                "body": body,
                "dedup_key": f"talk_about:{conversation_id}:{what.id}",
            },
            "dedup_key",
        )
        return True
