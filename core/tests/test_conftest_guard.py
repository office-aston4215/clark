from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from conftest import _new_rows, _settings, put_back_settings, supervisor_live

from clark.common.config import Config
from clark.common.testing import made_since
from clark.kernel.db import Db

pytestmark = pytest.mark.db


async def test_db_fixture_skips_while_supervisor_beats():
    """Uses a raw Db, not the guarded fixture, and restores the supervisor's row as found. Only the test stack."""
    try:
        cfg = Config.load_test()
    except ValueError as e:
        pytest.skip(str(e))
    d = await Db.connect(cfg)
    key = {"kind": "process", "id": "supervisor"}
    before = await d.select("heartbeats", **key)
    try:
        await d.upsert("heartbeats", {**key, "at": "now"})
        assert await supervisor_live(d) is True
        old = datetime.fromisoformat(await d.rpc("db_now")) - timedelta(hours=1)
        await d.upsert("heartbeats", {**key, "at": old.isoformat()})
        assert await supervisor_live(d) is False
    finally:
        if before:
            await d.upsert("heartbeats", before[0])
        else:
            await d.delete("heartbeats", **key)
        await d.client.remove_all_channels()


async def test_residue_check_sees_memory_tables(db):
    """A memory, a document and an entity left behind are named by the residue check; removed here again. The `db`
    fixture skips while the supervisor beats: a live `memory` process would embed and extract the probe."""
    since = await made_since(db)
    made = await db.rpc(
        "memory_write", p={"content": "residue probe", "epistemic_status": "inference", "writer": "owner"}
    )
    doc = await db.rpc(
        "memory_write",
        p={
            "writer": "owner",
            "epistemic_status": "external_info",
            "document": {"title": "residue probe", "chunks": []},
        },
    )
    entity = await db.insert("entities", {"name": "residue probe", "type": "other"})
    try:
        left = await _new_rows(db, {a["id"] for a in await db.select("agents")}, since)
        assert {t: [r["id"] for r in rows] for t, rows in left.items()} == {
            "memories": [made["id"]],
            "documents": [doc["id"]],
            "entities": [entity["id"]],
        }
    finally:
        await db.delete("memory_content", id=made["id"])
        await db.delete("documents", id=doc["id"])
        await db.delete("entities", id=entity["id"])


async def test_changed_settings_are_put_back_and_named(db):
    """The `db` fixture's settings check (what it runs at teardown); the fixture itself puts back the live value if
    an assert here fails."""
    real = await _settings(db)
    await db.rpc("setting_set", p_key="notify.home", p_value={"lat": 1.0, "lon": 2.0, "radius_m": 3.0})
    found = await put_back_settings(db, {**real, "notify.home": None})
    assert found == ['notify.home={"lat": 1.0, "lon": 2.0, "radius_m": 3.0}']
    assert await db.setting("notify.home") is None  # a JSON null is put back too
    assert await put_back_settings(db, real) == ([] if real["notify.home"] is None else ["notify.home=null"])
    assert await _settings(db) == real


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("devices", {"id": str(uuid4()), "name": "leak", "platform": "android"}),
        ("removed_devices", {"id": str(uuid4())}),
    ],
)
async def test_left_device_rows_count_as_leaks(db, table, row):
    """Device rows a test leaves are found by the fixture's leak check (`left rows behind`); this test removes its
    own."""
    started = await made_since(db)
    await db.insert(table, row)
    try:
        assert [r["id"] for r in (await _new_rows(db, set(), started))[table]] == [row["id"]]
    finally:
        await db.delete(table, id=row["id"])


async def test_a_row_made_across_a_clock_step_is_found(db):
    """The database's clock steps back between `made_since` and the insert: the row is stamped before its time."""
    since = await made_since(db)
    stamped = datetime.fromisoformat(await db.rpc("db_now")) - timedelta(seconds=1)
    row = await db.insert("removed_devices", {"id": str(uuid4()), "removed_at": stamped.isoformat()})
    try:
        assert [r["id"] for r in (await _new_rows(db, set(), since))["removed_devices"]] == [row["id"]]
    finally:
        await db.delete("removed_devices", id=row["id"])
