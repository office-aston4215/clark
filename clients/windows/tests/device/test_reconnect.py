"""The device app's reconnect waits double from RECONNECT_FIRST_SECONDS to RECONNECT_MAX_SECONDS, and a welcome
starts them again from the first."""

import asyncio
import time
import uuid

import pytest

from clark.common import hosted
from clark.device import link as device


async def test_reconnect_backs_off_and_a_welcome_resets_it(monkeypatch):
    attempts, waits, links = [], [], []

    async def connection():
        attempts.append(1)
        if len(attempts) == 8:  # one attempt reaches a welcome, then drops
            app.connected = True
        raise OSError("refused")

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 10:
            raise asyncio.CancelledError

    config = {
        "url": "ws://127.0.0.1:1/devices",
        "device_id": str(uuid.uuid4()),
        "name": "test laptop",
        "hosted_url": "https://example.supabase.co",
        "publishable_key": "pk",
    }
    session = hosted.Session("a", "r", int(time.time()) + 3600, "u")
    app = device.Device(config, session, on_notify=lambda state: None)
    app.on_linked = links.append
    monkeypatch.setattr(app, "_connection", connection)
    monkeypatch.setattr(device.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await app.run()
    assert waits == [1, 2, 4, 8, 16, 30, 30, 1, 2, 4]
    assert links == [False]  # only the attempt that was linked ends a link


def test_only_old_mic_frames_are_stale():
    from clark.protocol.contracts import BinaryFrame
    from clark.protocol.voice_link import MAX_RELAY_DELAY_SECONDS

    mic, screen = BinaryFrame.pack(BinaryFrame.MIC, 1, b"\0\0"), BinaryFrame.pack(BinaryFrame.SCREEN, 1, b"png")
    late = MAX_RELAY_DELAY_SECONDS + 1
    assert device.stale_mic(mic, late) and not device.stale_mic(mic, MAX_RELAY_DELAY_SECONDS)
    assert not device.stale_mic(screen, late) and not device.stale_mic('{"type": "talk_end"}', late)
