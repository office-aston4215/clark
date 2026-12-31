"""Settings' values, audit and backup: settings and audit against the real tables (marker db); backup and the key with a
fake keyring and a temporary backup folder."""

import base64
import io
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from clark.backup import dump
from clark.backup.crypt import encrypt, key_from_text, new_key_text
from clark.kernel import google
from clark.kernel.audit import audit
from clark.kernel.settings_spec import SPEC
from clark.protocol import seal, ui
from clark.ui_api import ops, views
from clark.ui_api import seal as seal_key
from clark.ui_api import system as page

CALLER = ops.Caller(str(uuid.uuid4()), "windows")


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


class Audits:
    def __init__(self):
        self.rows = []

    async def rpc(self, name, **params):
        self.rows.append(params)


@pytest.mark.db
async def test_settings_set_checks_and_names_the_owning_page(db):
    before = await db.setting("tasks.stall_seconds")
    try:
        assert (await call(db, "settings.set", key="tasks.stall_seconds", value=60)).data["warning"]
        assert await db.setting("tasks.stall_seconds") == 60
        assert (await call(db, "settings.set", key="tasks.stall_seconds", value="x")).code == "invalid"
        out = await call(db, "settings.set", key="voice.stt", value=[])
        assert out.code == "refused" and "Settings → Voice" in out.message
        assert (await call(db, "settings.set", key="no.such", value=1)).code == "not_found"
        view = await views.VIEWS["settings"].read(db, {})
        assert view["settings"].keys() == SPEC.keys() and view["settings"]["tasks.stall_seconds"] == 60
        assert isinstance(view["home"], bool)
    finally:
        await db.rpc("setting_set", p_key="tasks.stall_seconds", p_value=before)


@pytest.mark.db
async def test_audit_pages_newest_first_and_hides_test_rows(db):
    action = f"t{uuid.uuid4().hex[:8]}.probe"
    for n in range(3):
        await audit(db, action, f"n{n}")
    first = (await call(db, "audit.page", action=[action])).data
    assert first["rows"] == [] and not first["more"]  # the tests' own rows (actor test) only when asked
    mine = (await call(db, "audit.page", action=["no.such", action], actor="test")).data["rows"]  # any of the prefixes
    assert [r["target"] for r in mine] == ["n2", "n1", "n0"]
    assert (await call(db, "audit.page", action=["a},b{"])).code == "invalid"
    older = (await call(db, "audit.page", action=[action], actor="test", before=mine[0]["id"])).data["rows"]
    assert [r["target"] for r in older] == ["n1", "n0"]
    assert first["devices"] == {}  # no row names a device


@pytest.mark.db
async def test_audit_names_the_device_of_a_row(db):
    device = await db.insert("devices", {"id": str(uuid.uuid4()), "name": "t-audit", "platform": "windows"})
    try:
        action = f"t{uuid.uuid4().hex[:8]}.probe"
        await audit(db, action, details={"device": device["id"]})
        data = (await call(db, "audit.page", action=[action], actor="test")).data
        assert data["devices"] == {device["id"]: "t-audit"}
    finally:
        await db.delete("devices", id=device["id"])


async def test_calendar_list_marks_the_chosen_and_keeps_one_it_cannot_read(monkeypatch):
    class Db:
        def __init__(self):
            self.settings = {
                "google.accounts": ["a@x.com", "b@x.com", "c@x.com"],
                "google.pubsub": {"account": "a@x.com"},
                "notify.busy_calendars": [],
            }

        async def setting(self, key):
            return self.settings[key]

    class Api:
        def __init__(self, account):
            self.account = account
            self.checked = (datetime.now(UTC), "not_connected") if account == "b@x.com" else None

        async def call(self, method, url, **kw):
            if self.account == "b@x.com":
                raise google.NotConnected("not_connected")
            if self.account == "c@x.com":
                raise google.GoogleError("backendError", 503)
            return {"items": [{"id": "a@x.com", "summary": "A", "primary": True}, {"id": "h", "summary": "Holidays"}]}

    monkeypatch.setattr(google, "api_for", Api)
    db = Db()
    out = (await call(db, "calendar.list")).data
    # none chosen: the main one
    assert [(c["name"], c["on"]) for c in out["calendars"]] == [
        ("A", True),
        ("Holidays", False),
    ]
    assert (out["failed"], out["signed_out"]) == (["c@x.com"], ["b@x.com"])
    db.settings["notify.busy_calendars"] = [
        {"account": "a@x.com", "calendar": "h"},
        {"account": "b@x.com", "calendar": "w"},
    ]
    out = (await call(db, "calendar.list")).data
    assert [(c["account"], c["calendar"], c["on"]) for c in out["calendars"]] == [
        ("a@x.com", "a@x.com", False),
        ("a@x.com", "h", True),
        ("b@x.com", "w", True),
    ]


@pytest.mark.db
async def test_the_status_view_has_the_voice_gate(db):
    data = await views.VIEWS["status"].read(db, {})
    assert "eligible" in data["voice_gate"] and "processes" in data


@pytest.fixture
def keys(monkeypatch):
    store: dict[str, str] = {}
    private = seal.private_raw(X25519PrivateKey.generate())
    monkeypatch.setattr(seal_key, "opened", lambda s: seal.unseal(private, s))
    monkeypatch.setattr(page.keyring, "get_password", lambda svc, k: store.get(k))
    monkeypatch.setattr(page.keyring, "set_password", lambda svc, k, v: store.__setitem__(k, v))
    return store, seal.public_of(private)


async def test_the_backup_key_goes_in_sealed_and_comes_out_sealed(keys):
    store, public = keys
    db, text = Audits(), new_key_text()
    assert (await call(db, "backup.import_key", key={"sealed": seal.seal(public, "short")})).code == "invalid"
    assert (await call(db, "backup.import_key", key={"sealed": seal.seal(public, text + "\n")})).ok
    assert key_from_text(store["backup.key"]) == key_from_text(text)
    app = X25519PrivateKey.generate()
    out = await call(db, "backup.export_key", id="backup", key=seal.public_of(seal.private_raw(app)))
    assert seal.unseal(seal.private_raw(app), out.data["sealed"]) == store["backup.key"]
    assert text not in str(db.rows) and [r["p_action"] for r in db.rows] == ["backup.import_key", "backup.export_key"]
    assert (await call(db, "backup.export_key", key=seal.public_of(seal.private_raw(app)))).ok  # the id is optional
    store.clear()
    assert (
        await call(db, "backup.export_key", id="backup", key=seal.public_of(seal.private_raw(app)))
    ).code == "not_found"


async def test_a_drill_names_the_tables_that_miss_rows(keys, monkeypatch, tmp_path):
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(dump, "load_key", lambda: b"k")
    (tmp_path / "clark-1.dump.enc").write_bytes(b"x")
    rows = [("public.audit_log", 7, 8), ("public.tasks", 3, 2)]

    async def drill(path, key):
        return rows

    monkeypatch.setattr(dump, "drill", drill)
    assert (await call(Audits(), "backup.drill")).data == {
        "name": "clark-1.dump.enc",
        "counted": True,
        "differs": ["public.tasks"],
    }
    rows[:] = [("public.tasks", None, 2)]  # a file from before the counts were kept
    assert (await call(Audits(), "backup.drill")).data["counted"] is False


class Log(Audits):
    """An audit log that can be read: rows as `db.select` gives them, oldest first."""

    def __init__(self, *rows):
        super().__init__()
        self.log = [
            {"at": f"2026-12-20T0{i}:00:00+00:00", "action": a, "target": t, "details": d}
            for i, (a, t, d) in enumerate(rows)
        ]

    async def select(self, table, *, order=None, in_=None, columns="*", **eq):
        assert table == "audit_log"
        return [
            r
            for r in self.log
            if all(r[k] == v for k, v in eq.items()) and all(r[k] in v for k, v in (in_ or {}).items())
        ]


async def test_the_backup_view_tells_failed_checks_and_the_last_restore(keys, monkeypatch, tmp_path):
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(page.Config, "load", classmethod(lambda cls: SimpleNamespace(mode="local")))
    for n in (1, 2, 3):
        (tmp_path / f"clark-{n}.dump.enc").write_bytes(b"x")
    db = Log(
        ("backup.run", "clark-1.dump.enc", {"result": "failed", "stage": "prune", "error": "busy"}),
        ("backup.run", "clark-2.dump.enc", {"result": "failed", "stage": "check", "error": "damaged"}),
        ("backup.run", "clark-3.dump.enc", {"result": "ok"}),
        ("backup.restore.start", "clark-3.dump.enc", {}),
        ("backup.restore", "clark-3.dump.enc", {"result": "failed", "error": "psql exited with code 3"}),
    )
    view = await views.VIEWS["backup"].read(db, {})
    assert [(b["name"][6], b.get("failed_check")) for b in view["backups"]] == [
        ("3", None),
        ("2", "damaged"),
        ("1", None),
    ]
    assert view["last_restore"] == {
        "at": "2026-12-20T04:00:00+00:00",
        "name": "clark-3.dump.enc",
        "result": "failed",
        "error": "psql exited with code 3",
    }
    assert (view["mode"], view["has_key"], view["key_exported"]) == ("local", False, False)
    assert (await views.VIEWS["backup"].read(Log(("backup.export_key", "", {})), {}))["key_exported"] is True
    db.log.pop()  # the restore process never wrote its end
    assert (await views.VIEWS["backup"].read(db, {}))["last_restore"]["result"] == "started"
    db.log.clear()
    assert (await views.VIEWS["backup"].read(db, {}))["last_restore"] is None


async def test_importing_another_backup_key_must_be_meant(keys):
    store, public = keys
    db, first, second = Audits(), new_key_text(), new_key_text()
    assert (await call(db, "backup.import_key", key={"sealed": seal.seal(public, first)})).ok
    assert (await call(db, "backup.import_key", key={"sealed": seal.seal(public, first)})).ok  # the same one: no harm
    out = await call(db, "backup.import_key", key={"sealed": seal.seal(public, second)})
    assert out.code == "refused" and key_from_text(store["backup.key"]) == key_from_text(first)
    assert (await call(db, "backup.import_key", key={"sealed": seal.seal(public, second)}, replace=True)).ok
    assert key_from_text(store["backup.key"]) == key_from_text(second)


async def test_restore_checks_the_file_before_it_starts_the_process(keys, monkeypatch, tmp_path):
    store, _ = keys
    key = key_from_text(new_key_text())
    store["backup.key"] = base64.b64encode(key).decode()
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(dump, "load_key", lambda: key)
    started = []
    monkeypatch.setattr(page, "_spawn_restore", started.append)
    damaged = tmp_path / "clark-1.dump.enc"
    damaged.write_bytes(b"garbage")
    db = Audits()
    assert (await call(db, "backup.restore", name="../x")).code == "refused"
    assert (await call(db, "backup.restore", name=damaged.name)).code == "refused" and started == []
    good = tmp_path / "clark-2.dump.enc"
    newest = page.restore.repo_migrations()[-1]
    with good.open("wb") as f:
        encrypt(
            key,
            {"format": 2, "created_at": "2026-12-11T04:00:00+00:00", "migration": newest, "mode": "local"},
            b"{}",
            io.BytesIO(b"PGDMP" + bytes(3000)),
            f,
        )
    assert (await call(db, "backup.restore", name=good.name)).ok and started == [good.name]
    made = []

    async def run_backup(db, spare=None):
        made.append(spare)
        if len(made) > 1:
            raise dump.BackupError("the disk is full")

    monkeypatch.setattr(dump, "run_backup", run_backup)
    assert (await call(db, "backup.restore", name=good.name, backup_first=True)).ok and made == [good]
    out = await call(db, "backup.restore", name=good.name, backup_first=True)
    assert out.code == "refused" and len(started) == 2  # no backup of today: nothing is replaced
    listed = page.restore.backups()
    assert [b["name"] for b in listed] == [good.name, damaged.name] and listed[1]["unreadable"]
