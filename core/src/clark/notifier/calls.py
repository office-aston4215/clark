"""The call schedule: one `step` per notifier pass over the one live call. The notifier rings,
waits, rings again and cancels; `voice` answers, declines, drops and hangs up through the call_* functions. Every write
here is a call_* function or an update filtered on the state and `tries` the pass read, so a pass that races an answer
or a drop changes nothing. `tries` counts rings: each redial adds one, and so does a drop (`call_drop`), so the dedup
key of the event an answer writes is new on every connection."""

from datetime import datetime, timedelta

from clark.kernel import voice_gate
from clark.notifier import ladder

CALL_LINE = "The owner answered your call: speak first.\n"


async def live(db) -> dict | None:
    """The live call (at most one: a unique index), or None."""
    rows = await db.select("calls", in_={"state": ladder.LIVE})
    return rows[0] if rows else None


async def _end(db, call: dict, reason: str) -> None:
    await db.rpc("call_finish", p_call=call["id"], p_reason=reason, p_result=reason)


async def step(db, now: datetime) -> datetime | None:
    """One pass; the call's next deadline (None when no call is live or nothing is timed)."""
    call = await live(db)
    if call is None:
        return None
    (system,) = await db.select("system_state", id=1)
    if system["emergency_stop"]:
        await _end(db, call, "stopped")
        return None
    reports = call["origin"] == "ladder"
    # A core call carries reports too: `call_ring` joins any live call, and they are told when it is answered.
    rows = await db.select("messages", order="created_at", call_id=call["id"])
    calling = [r for r in rows if r["ladder_state"] == "calling"]
    if reports and call["state"] != "connected":
        # A report told on this call whose result is not known yet (a drop, before `ladder.results`) still holds it.
        told = any(r["ladder_state"] == "speaking" and r["ladder_result"] is None for r in rows)
        if not told and all(r["read_at"] for r in calling):
            await _end(db, call, "cancelled")  # read on some device (or nothing left): nothing to ring for
            return None
        if await db.select("conversations", is_null=("closed_at", "call_id")):
            await _end(db, call, "cancelled")  # the owner's own conversation: the gate is open, the ladder speaks
            return None
    read = {"id": call["id"], "state": call["state"], "tries": call["tries"]}  # the filter of every write below
    if call["state"] == "ringing":
        until = datetime.fromisoformat(call["ring_until"])
        if now < until:
            return until
        next_at = now + timedelta(seconds=await db.setting("call.retry_seconds"))
        await db.update("calls", {"state": "waiting", "next_at": next_at.isoformat()}, **read)
        return next_at
    if call["state"] == "waiting":
        due = datetime.fromisoformat(call["next_at"])
        if now < due:
            return due
        if reports:
            if (await voice_gate.eligible(db, now))[0]:
                await _end(db, call, "cancelled")  # the ladder speaks its reports at the next pass
                return None
            if quiet := await voice_gate.quiet_until(db, now):
                return quiet  # no redial until the quiet hours end
            if not calling:
                return None  # its reports' results come first (their change wakes the next pass)
        elif await db.select("conversations", is_null=("closed_at", "call_id")):
            # A core call never rings into the owner's own conversation (no second voice channel): it waits a period.
            next_at = now + timedelta(seconds=await db.setting("call.retry_seconds"))
            await db.update("calls", {"next_at": next_at.isoformat()}, **read)
            return next_at
        ring_until = now + timedelta(seconds=await db.setting("call.ring_seconds"))
        await db.update(
            "calls",
            {"state": "ringing", "ring_until": ring_until.isoformat(), "tries": call["tries"] + 1, "dropped": False},
            **read,
        )
        return ring_until
    if not await db.select("conversations", call_id=call["id"], is_null=("closed_at",)):
        return None  # answered; its conversation is not open yet
    core = await db.core()
    if calling:  # once spoken they are `speaking`: a later pass writes nothing
        ids = [r["id"] for r in calling]
        body = ladder.LADDER_TEXT + CALL_LINE + ladder.lines(calling)
        # No row joins this call once its conversation is open (the gate is open then, voice_gate condition 3, so a new
        # due report goes the plain ladder way): no late row can attach to an event already spoken under this key.
        key = f"report_ladder:call:{call['id']}:{call['tries']}"
        await db.rpc("ladder_speak", p_core=core["id"], p_ids=ids, p_body=body, p_key=key)
    if reports:
        return None
    key = f"call_answered:{call['id']}:{call['tries']}"
    if not await db.select("events", dedup_key=key):
        await db.insert_new(
            "events",
            {
                "agent_id": core["id"],
                "source": "call_answered",
                "payload": {"call": call["id"]},
                "dedup_key": key,
                "body": f"The owner answered your call. Your reason: {call['reason']}",
            },
            "dedup_key",
        )
    return None
