import uuid

import pytest

from clark.kernel import tasks

pytestmark = pytest.mark.db


async def test_tree_nests_and_retry_carries_the_result(db):
    slug = f"t-tasks-{uuid.uuid4().hex[:8]}"
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    try:
        root = await db.insert("tasks", {"agent_id": agent["id"], "title": "root job", "state": "waiting"})
        child = await db.insert("tasks", {"agent_id": agent["id"], "parent_id": root["id"], "title": "child job"})
        grand = await db.insert(
            "tasks",
            {
                "agent_id": agent["id"],
                "parent_id": child["id"],
                "title": "grand job",
                "body": "count the files in C:\\work",
            },
        )
        lines = await tasks.tree(db, root["id"])
        assert [line.split()[0] for line in lines] == [root["id"], child["id"], grand["id"]]
        assert lines[1].startswith("  " + child["id"]) and lines[2].startswith("    " + grand["id"])
        assert slug in lines[1] and "child job" in lines[1]
        with pytest.raises(tasks.TaskError, match="is not closed"):
            await tasks.retry(db, root["id"])
        await db.update("tasks", {"state": "failed", "result": {"reason": "Boom"}}, id=grand["id"])
        new = await tasks.retry(db, grand["id"], "try smaller")
        assert (new["agent_id"], new["title"], new["state"]) == (agent["id"], "grand job", "open")
        assert "Boom" in new["body"] and "Note from the owner: try smaller" in new["body"] and new["parent_id"] is None
        assert new["body"].startswith("Note from the owner: try smaller\n")
        assert "is data from outside Clark (previous attempt)" in new["body"]  # the carried part is fenced
        assert "The task was:\ncount the files in C:\\work" in new["body"]  # the old body is the retry's input too
        with pytest.raises(tasks.TaskError, match="does not exist"):
            await tasks.tree(db, str(uuid.uuid4()))
    finally:
        await db.delete("agents", id=agent["id"])


async def test_cancel_stops_the_device_sessions_of_the_tree_only(db):
    slug, device = f"t-tasks-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
    agent = await db.insert("agents", {"slug": slug, "name": slug, "enabled": False})
    other = str(uuid.uuid4())
    for d in (device, other):
        await db.insert("devices", {"id": d, "name": f"t-{d[:8]}", "platform": "windows"})
    try:
        root = await db.insert("tasks", {"agent_id": agent["id"], "title": "root", "state": "waiting"})
        child = await db.insert("tasks", {"agent_id": agent["id"], "parent_id": root["id"], "title": "child"})
        apart = await db.insert("tasks", {"agent_id": agent["id"], "title": "apart"})
        mine = await db.insert(
            "device_sessions", {"device_id": device, "agent_id": agent["id"], "task_id": child["id"], "goal": "g"}
        )
        not_mine = await db.insert(
            "device_sessions", {"device_id": other, "agent_id": agent["id"], "task_id": apart["id"], "goal": "g"}
        )
        assert (await tasks.cancel(db, root["id"], "plan changed"))["cancelled"] == 2
        assert (await db.select("device_sessions", id=mine["id"]))[0]["stop_at"]
        assert (await db.select("device_sessions", id=not_mine["id"]))[0]["stop_at"] is None
    finally:
        await db.delete("agents", id=agent["id"])
        for d in (device, other):
            await db.delete("devices", id=d)
