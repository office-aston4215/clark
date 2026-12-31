"""The `system` sweep closes `device_sessions` rows whose Agent process stopped beating."""

import uuid
from datetime import datetime

import pytest

from clark.system import periodic

pytestmark = pytest.mark.db


async def test_stale_session_closed(db):
    stale = await db.insert("agents", {"slug": f"t-sweep-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
    live = await db.insert("agents", {"slug": f"t-sweep-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
    devices = [
        await db.insert("devices", {"id": str(uuid.uuid4()), "name": "t-dev", "platform": "windows"}) for _ in range(2)
    ]
    try:
        await db.upsert("heartbeats", {"kind": "process", "id": f"agent:{live['slug']}", "at": "now"})
        gone = await db.insert("device_sessions", {"device_id": devices[0]["id"], "agent_id": stale["id"], "goal": "g"})
        kept = await db.insert("device_sessions", {"device_id": devices[1]["id"], "agent_id": live["id"], "goal": "g"})
        await periodic.sweep_devices(
            db, await db.setting("tasks.stall_seconds"), datetime.fromisoformat(await db.rpc("db_now"))
        )
        (gone,) = await db.select("device_sessions", id=gone["id"])
        (kept,) = await db.select("device_sessions", id=kept["id"])
        assert gone["outcome"] == "abandoned" and gone["ended_at"]
        assert kept["outcome"] is None and kept["ended_at"] is None
    finally:
        for d in devices:
            await db.delete("devices", id=d["id"])  # cascades to device_sessions
        for a in (stale, live):
            await db.delete("agents", id=a["id"])
            await db.delete("heartbeats", kind="process", id=f"agent:{a['slug']}")
