"""`voice` against the live local stack: the paths a schema mismatch would break silently (voice review D-I2). Each
test removes its rows (D-AW); no token provider is reached (the token round is stood in)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.agent.spans import CUT_MARK
from clark.protocol.contracts import EntryToken, Utterance
from clark.protocol.voice_link import CoreSpan
from clark.voice import tokens
from clark.voice.server import Voice

pytestmark = pytest.mark.db


class Link:
    """A device relay that keeps nothing."""

    async def send(self, data):
        pass

    async def close(self):
        pass


@pytest.fixture
async def linked(db, monkeypatch):
    """(a `voice` with a test device linked, the device id, message ids to remove). The device's conversations and
    their turns go with it."""
    assert not await db.select("conversations", is_null=("closed_at",)), "an earlier test left a conversation open"

    async def token(entry, kind, store):
        return EntryToken(token="t", expires_at=datetime.now(UTC) + timedelta(minutes=10))

    monkeypatch.setattr(tokens, "mint", token)
    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "voice test", "platform": "windows"})
    v, made = Voice(db), []
    v.links.devices[device["id"]] = Link()
    try:
        yield v, device["id"], made
    finally:
        async with v.lock:
            await v._close("owner")
        await asyncio.gather(*v.tasks)
        for message_id in made:
            await db.delete("message_content", id=message_id)
        await db.delete("devices", id=device["id"])


async def core_row(db, made, body):
    """A Core [Conversation] span row, as the executor inserts it."""
    row = await db.insert(
        "messages", {"from_agent": (await db.core())["id"], "to_agent": None, "body": body, "label": "conversation"}
    )
    made.append(row["id"])
    return row["id"]


async def opened(v, device_id):
    async with v.lock:
        await v._open(device_id)
    return v.conv.current[0]


async def spoken(v, message_id, text):
    await v.from_core(CoreSpan(message_id=message_id, reply_to=None, text=text, start=True, end=True))


async def test_recover_marks_opening_report(db, linked):
    """`voice` stopped with a conversation a voice report opened: the report (older than `opened_at`) is unheard,
    also when the owner spoke since."""
    _, device_id, made = linked
    report = await core_row(db, made, "voice test report")
    conversation = await db.insert("conversations", {"device_id": device_id, "opened_by": report})
    owner = await db.insert(
        "messages",
        {"to_agent": (await db.core())["id"], "body": "voice test reply", "spoken": True, "device_id": device_id},
    )
    made.append(owner["id"])
    await Voice(db).rows.recover()
    assert (await db.select("messages", id=report))[0]["unheard"] is True
    (row,) = await db.select("conversations", id=conversation["id"])
    assert row["close_reason"] == "restart" and row["closed_at"]


async def test_utterance_writes_message_and_turn(db, linked):
    v, device_id, made = linked
    cid = await opened(v, device_id)
    await v.from_device(
        device_id, Utterance(conversation_id=cid, text="voice test words", provider="azure", marks={"final": 300})
    )
    (message,) = await db.select("messages", device_id=device_id)
    made.append(message["id"])
    assert (message["to_agent"], message["from_agent"], message["body"], message["spoken"]) == (
        (await db.core())["id"],
        None,
        "voice test words",
        True,
    )
    (turn,) = await db.select("voice_turns", message_id=message["id"])
    assert (turn["conversation_id"], turn["stt"], turn["marks"]["final"]) == (cid, "azure", 300)


async def test_close_marks_unheard(db, linked):
    v, device_id, made = linked
    cid = await opened(v, device_id)
    message_id = await core_row(db, made, "Never heard.")
    await spoken(v, message_id, "Never heard.")
    async with v.lock:
        await v._close("silence")
    assert (await db.select("messages", id=message_id))[0]["unheard"] is True
    (row,) = await db.select("conversations", id=cid)
    assert row["close_reason"] == "silence" and row["closed_at"]


async def test_cut_and_unheard_respect_guard(db, linked):
    """The executor's cut write and `voice`'s unheard write both land; a cut span is never unheard."""
    v, device_id, made = linked
    await opened(v, device_id)
    cut = await core_row(db, made, "Cut here.")
    await spoken(v, cut, "Cut here.")
    await v.speech.cut_in()
    await db.update("message_content", {"body": "Cut" + CUT_MARK}, id=cut)  # as `span_cut`
    await db.update("message_delivery", {"cut": True}, message_id=cut)
    left = await core_row(db, made, "Left unheard.")
    await spoken(v, left, "Left unheard.")
    async with v.lock:
        await v._close("silence")
    # the executor's guarded write
    assert await db.update("message_delivery", {"unheard": True}, message_id=cut, cut=False) == []
    (cut_row,) = await db.select("messages", id=cut)
    assert (cut_row["cut"], cut_row["unheard"]) == (True, False)
    assert (await db.select("messages", id=left))[0]["unheard"] is True
