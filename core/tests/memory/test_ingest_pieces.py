"""The parts of ingestion, each alone: no database, no Google."""

from clark.memory.worker import ingest_store
from clark.memory.worker.ingest_drive import DriveFolders
from clark.memory.worker.ingest_store import Files, Reports


class Db:
    def __init__(self):
        self.updates = []

    async def update(self, table, values, **match):
        self.updates.append((table, values, match))


async def test_core_hears_once_per_run_of_an_unreachable_source(monkeypatch):
    told, db = [], Db()

    async def core_error(_, body):
        told.append(body)

    monkeypatch.setattr(ingest_store, "core_error", core_error)
    reports, source = Reports(db), {"id": "s", "problem": None}
    for _ in range(2):
        await reports.unreachable(source, "Gone.", "D:/x")
    assert len(told) == 1 and source["problem"] == "Gone." and len(db.updates) == 1
    await reports.reachable(source)
    assert source["problem"] is None
    await reports.unreachable(source, "Gone.", "D:/x")
    assert len(told) == 2


async def test_an_unknown_drive_folder_is_asked_for_once():
    asked, parents = [], {"in": ["root"], "out": ["elsewhere"], "elsewhere": []}

    class Api:
        async def call(self, method, url, params):
            asked.append(folder := url.rsplit("/", 1)[-1])
            return {"id": folder, "parents": parents[folder]}

    drive = DriveFolders(None, Files(None), Reports(None), None, None)  # type: ignore[arg-type]
    drive.folders["s"], drive.outside["s"] = {"root"}, set()
    for _ in range(2):
        assert await drive._in_tree(Api(), "s", ["in"]) and not await drive._in_tree(Api(), "s", ["out"])
    assert asked == ["in", "out", "elsewhere"]
