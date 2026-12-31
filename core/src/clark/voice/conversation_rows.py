"""The `conversations` rows of `Voice`: at most one open (`conversations_one_open`), each close written with its reason
and tried again when it fails, the voice report that opened one, and the rows a stopped `voice` left open."""

import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)


class ConversationRows:
    def __init__(self, db, core: Callable[[], Awaitable[str]]):
        self.db, self.core = db, core  # `core()`: Core's agent id
        self.unclosed: list[tuple[str, str]] = []  # (conversation_id, reason) whose close update failed: tried again
        # (conversation_id, report span id) of a conversation a voice report opened: `opened_by` is written at the
        # span's next piece, which Core sends only once the span's row exists (its start comes before the insert).
        self.opener: tuple[str, str] | None = None

    async def close_left_open(self) -> None:
        """A row a failed close left open would refuse the next insert: closed first, with its reason when known; a
        failure raises."""
        reason = self.unclosed[-1][1] if self.unclosed else "restart"
        await self.db.update("conversations", {"closed_at": "now", "close_reason": reason}, is_null=("closed_at",))
        self.unclosed.clear()

    async def insert(self, conversation_id: str, device_id: str, call_id: str | None, opened_by: str | None) -> None:
        await self.db.insert("conversations", {"id": conversation_id, "device_id": device_id, "call_id": call_id})
        self.opener = (conversation_id, opened_by) if opened_by else None

    async def report_exists(self, message_id: str) -> None:
        """The span `message_id` has its row now: written as `opened_by` of the conversation it opened, if any."""
        if self.opener is None or self.opener[1] != message_id:
            return
        (conversation_id, _), self.opener = self.opener, None
        try:
            await self.db.update("conversations", {"opened_by": message_id}, id=conversation_id)
        except Exception:  # only `recover` reads it; Core marks a span `voice` lost to a restart (B-I3)
            log.exception("opened_by of conversation %s not written", conversation_id)

    async def close(self, conversation_id: str, reason: str) -> None:
        """A failed update is kept for `retry`."""
        try:
            await self._write_close(conversation_id, reason)
        except Exception:
            log.exception("conversation %s close not written", conversation_id)
            self.unclosed.append((conversation_id, reason))

    async def retry(self) -> None:
        """The closes a failed update left; a failure raises and keeps it and the rest for the next try."""
        for conversation_id, reason in list(self.unclosed):
            await self._write_close(conversation_id, reason)
            self.unclosed.remove((conversation_id, reason))

    async def _write_close(self, conversation_id: str, reason: str) -> None:
        await self.db.update("conversations", {"closed_at": "now", "close_reason": reason}, id=conversation_id)

    async def recover(self) -> None:
        """At start: a conversation left open by a stopped `voice` is closed. What was heard of it is unknown, so
        Core's spans since the owner last spoke in it (the answer that was playing) count as unheard; so does the voice
        report that opened it (`opened_by`, created before `opened_at`), unless the owner cut it."""
        for row in await self.db.select("conversations", is_null=("closed_at",)):
            since = row["opened_at"]
            spoken = await self.db.select(
                "messages", order="created_at", gt={"created_at": since}, spoken=True, device_id=row["device_id"]
            )
            if spoken:
                since = spoken[-1]["created_at"]
            if row.get("opened_by"):
                await self.db.update("message_delivery", {"unheard": True}, message_id=row["opened_by"], cut=False)
            for m in await self.db.select(
                "messages",
                is_null=("to_agent",),
                gt={"created_at": since},
                from_agent=await self.core(),
                label="conversation",
                cut=False,
            ):
                await self.db.update("message_delivery", {"unheard": True}, message_id=m["id"])
            await self._write_close(row["id"], "restart")
            log.info("conversation %s closed (restart)", row["id"])
