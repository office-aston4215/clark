"""The watch that asked for a talk heard on another device (`DeviceChoice.for_talk`): its screen shows where the talk
is and can end it."""

import uuid

from clark.protocol.contracts import TalkEnd, TalkMoved
from clark.voice.links import Links


class Asker:
    def __init__(self, links: Links):
        self.links = links
        self.id: str | None = None  # the watch, while its talk is open on another device
        # The id a talk had on another device before it came back to the watch (`Voice._come_back`): an End pressed
        # there meanwhile names it.
        self.came_from: str | None = None

    async def tell(self, watch: str, current: tuple[str, str], call_id: str | None) -> None:
        """`watch` asked for the open conversation `current` (its id and device); nothing to tell when it is heard on
        the watch itself."""
        conversation_id, device_id = current
        if watch == device_id:
            return
        if self.id != watch:
            await self.end(conversation_id)  # another watch asked before
        self.id = watch
        await self.links.to_device(
            watch,
            TalkMoved(
                conversation_id=uuid.UUID(conversation_id),
                device_name=await self.links.name(device_id) or "",
                call_id=uuid.UUID(call_id) if call_id else None,
            ),
        )

    async def end(self, conversation_id: str) -> None:
        """The talk is over, or another watch's: the screen closes."""
        watch, self.id = self.id, None
        if watch is not None:
            await self.links.to_device(watch, TalkEnd(conversation_id=uuid.UUID(conversation_id)))
