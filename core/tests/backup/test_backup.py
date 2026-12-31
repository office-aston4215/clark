"""Backups. Everything but the db-marked tests runs on fakes: Python one-liners stand in for pg_dump and
pg_restore, and the calls of `paused` that would stop Clark are recorded. The db-marked ones run the real pg_dump and
pg_restore against a scratch database. Credential Manager is always a fake (`vault`): no test reads or writes the real
keyring."""

import asyncio
import io
import json
import logging
import os
import signal
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import keyring
import pytest
from keyring.backends import Windows as winvault

from clark.backup import dump, pause
from clark.backup import restore as backup_restore
from clark.backup.crypt import (
    BackupError,
    decrypt,
    encrypt,
    key_from_text,
    key_to_text,
    read_header,
)
from clark.common.config import Config
from clark.common.wsl import SetupError
from clark.kernel import proc
from clark.kernel.status import render, snapshot
from clark.setup import run as setup_run

KEY = bytes(range(32))
HEADER = {"format": 2, "migration": "010000", "created_at": "2026-12-11T04:00:00+00:00", "mode": "local"}
PAYLOAD = b"PGDMP" + os.urandom(3000)


class FakeCredentials:
    """Credential Manager's generic credentials by target name, under keyring's real WinVaultKeyring."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_ENTERPRISE = 3

    def __init__(self):
        self.store = {}

    def _not_found(self, call):
        return winvault.pywintypes.error(1168, call, "Element not found.")

    def CredRead(self, Type, TargetName):
        if TargetName not in self.store:
            raise self._not_found("CredRead")
        return dict(self.store[TargetName])

    def CredWrite(self, Credential, Flags):
        self.store[Credential["TargetName"]] = {
            **Credential,
            "CredentialBlob": Credential["CredentialBlob"].encode("utf-16-le"),
        }

    def CredDelete(self, Type, TargetName):
        if self.store.pop(TargetName, None) is None:
            raise self._not_found("CredDelete")

    def CredEnumerate(self, Filter=None, Flags=0):
        if not self.store:
            raise self._not_found("CredEnumerate")
        return [dict(c) for c in self.store.values()]


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    """Every test here runs on a fake Credential Manager: a dump reads the keyring, a restore writes it."""
    return use_vault(monkeypatch, FakeCredentials())


def use_vault(monkeypatch, fake: FakeCredentials) -> FakeCredentials:
    """`fake` behind keyring's Windows backend and behind `dump.read_keyring`'s listing."""
    monkeypatch.setattr(winvault, "win32cred", fake)
    monkeypatch.setattr(dump, "win32cred", fake)
    monkeypatch.setattr(keyring.core, "_keyring_backend", winvault.WinVaultKeyring())
    return fake


class FakeDb:
    def __init__(self, keep=3, heartbeats=None):
        self.keep, self.heartbeats = keep, heartbeats or []
        self.audits, self.upserts = [], []

    async def rpc_rows(self, name, **args):  # errors_waiting: none
        return []

    async def setting(self, key):
        return {"backup.keep": self.keep, "tasks.stall_seconds": 600}[key]

    async def rpc(self, name, **args):
        if name == "audit_write":
            self.audits.append((args["p_action"], args["p_target"], args["p_details"]))
        if name == "agent_inbox":
            return []
        return datetime.now().astimezone().isoformat() if name == "db_now" else None

    async def upsert(self, table, row, on_conflict=""):
        self.upserts.append((table, row))
        return row

    async def core(self):
        return {"id": "core-id", "slug": "core"}

    async def select(self, table, **eq):
        if table == "heartbeats":
            return [h for h in self.heartbeats if all(h.get(k) == v for k, v in eq.items())]
        if table == "system_state":
            return [{"emergency_stop": False}]
        return []


@pytest.fixture
def tools(monkeypatch, tmp_path):
    """Fake pg_dump / pg_restore / psql: `pg_dump` prints PAYLOAD (or fails); `pg_restore -f -` copies its stdin to
    restored.bin and stdout (or fails after that); the restoring `psql -f -` records what it is sent in sql_in.bin."""
    state = SimpleNamespace(
        dump_exit=0, restore_exit=0, restored=tmp_path / "restored.bin", sql_in=tmp_path / "sql_in.bin"
    )

    def argv(tool, *args, database="postgres", user="postgres", stdin=False, connect=True):
        if tool == "pg_dump":
            code = f"import sys; sys.stdout.buffer.write({PAYLOAD!r}); sys.exit({state.dump_exit})"
        elif tool == "psql" and "-f" in args:
            code = (
                f"import sys; f = open({str(state.sql_in)!r}, 'wb')\n"
                "for b in iter(lambda: sys.stdin.buffer.read(1024), b''): f.write(b); f.flush()"
            )
        elif tool == "psql":
            code = "pass"  # no publication, nothing to print
        else:
            code = (
                f"import sys; d = sys.stdin.buffer.read(); open({str(state.restored)!r}, 'wb').write(d)\n"
                f"sys.stdout.buffer.write(d); sys.stdout.flush(); sys.exit({state.restore_exit})"
            )
        return [sys.executable, "-c", code]

    monkeypatch.setattr(dump, "_argv", argv)
    monkeypatch.setattr(dump, "_outside_dependents", lambda database: [])
    # the venv is inside the repository, which resolve_exe refuses
    monkeypatch.setattr(dump, "resolve_exe", lambda a: a)
    monkeypatch.setattr(dump, "exe_cwd", lambda a: None)
    monkeypatch.setattr(dump, "_header", lambda: dict(HEADER))
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(dump, "load_key", lambda: KEY)
    return state


def make_files(folder: Path, *names: str) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"old " + name.encode())
    return [folder / n for n in names]


OLD = [f"clark-2025010{d}T040000Z.dump.enc" for d in range(1, 4)]


async def test_failed_dump_keeps_old_files_and_no_partial(tools, tmp_path):
    old = make_files(dump.BACKUP_DIR, *OLD)
    tools.dump_exit = 3
    db = FakeDb(keep=1)  # a success would prune down to one file; a failure must not
    with pytest.raises(BackupError, match="pg_dump"):
        await dump.run_backup(db)
    assert sorted(p.name for p in dump.BACKUP_DIR.iterdir()) == OLD
    assert all(p.read_bytes() == b"old " + p.name.encode() for p in old)
    assert [(a, d["result"]) for a, _, d in db.audits] == [("backup.run", "failed")]
    assert db.upserts == []  # no heartbeat for a failure


async def test_a_new_backup_that_does_not_decrypt_prunes_nothing(tools, monkeypatch):
    old = make_files(dump.BACKUP_DIR, *OLD)
    written = dump.dump_to

    async def damaged(path, key):
        await written(path, key)
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(bytes(data))

    monkeypatch.setattr(dump, "dump_to", damaged)
    db = FakeDb(keep=1)
    with pytest.raises(BackupError, match="damaged"):
        await dump.run_backup(db)
    assert len(list(dump.BACKUP_DIR.iterdir())) == len(OLD) + 1  # the new file is kept too
    assert all(p.read_bytes() == b"old " + p.name.encode() for p in old)
    assert [(a, d["result"]) for a, _, d in db.audits] == [("backup.run", "failed")]
    assert db.audits[-1][2]["stage"] == "check"  # the file stays in the list and must not look like a good one
    assert db.upserts == []


async def test_successful_run_writes_file_prunes_beats_and_audits(tools):
    make_files(dump.BACKUP_DIR, *OLD)
    db = FakeDb(keep=3)
    await dump.run_backup(db)
    names = sorted(p.name for p in dump.BACKUP_DIR.iterdir())
    assert len(names) == 3 and names[:2] == OLD[1:] and names[-1].endswith(".dump.enc")  # the oldest of four gone
    out = io.BytesIO()
    with (dump.BACKUP_DIR / names[-1]).open("rb") as f:
        assert decrypt(KEY, f, out) == (HEADER, b"{}")
    assert out.getvalue() == PAYLOAD
    ((action, target, details),) = db.audits
    assert (action, target, details["result"]) == ("backup.run", names[-1], "ok")
    assert db.upserts == [("heartbeats", {"kind": "backup", "id": "last", "at": "now"})]
    assert KEY.hex() not in str(db.audits) and key_to_text(KEY) not in str(db.audits)


def test_prune_keeps_newest_three(tmp_path):
    names = [f"clark-2026121{d}T040000Z.dump.enc" for d in range(1, 6)]
    make_files(tmp_path, *names, "notes.txt", "clark-x.dump.partial")
    removed = dump.prune(tmp_path, 3)
    assert sorted(p.name for p in removed) == names[:2]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([*names[2:], "notes.txt", "clark-x.dump.partial"])
    oldest = min(tmp_path.glob("clark-*.dump.enc"))
    assert oldest not in dump.prune(tmp_path, 1, spare=oldest) and oldest.is_file()  # about to be restored
    assert dump.prune(tmp_path, 0) and len(list(tmp_path.glob("clark-*.dump.enc"))) == 1  # never prunes to nothing


def test_prune_never_deletes_the_file_just_written(tmp_path):
    ahead = [f"clark-20990101T04000{d}Z.dump.enc" for d in range(3)]  # made while the clock ran ahead
    (new,) = make_files(tmp_path, "clark-20261211T040000Z.dump.enc")
    make_files(tmp_path, *ahead)
    removed = dump.prune(tmp_path, 3, protect=new)
    assert new.exists() and [p.name for p in removed] == ahead[:1]
    assert len(list(tmp_path.glob("clark-*.dump.enc"))) == 3


async def test_a_new_backup_survives_prune_when_the_clock_ran_ahead(tools):
    make_files(dump.BACKUP_DIR, *[f"clark-20990101T04000{d}Z.dump.enc" for d in range(3)])
    path = await dump.run_backup(FakeDb(keep=3))
    assert path.exists() and len(list(dump.BACKUP_DIR.glob("clark-*.dump.enc"))) == 3


async def test_the_drill_compares_with_the_counts_of_the_dump(tools, monkeypatch):
    """Clark goes on writing after a backup: only rows the restored copy lacks are a difference."""
    dump.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    path = dump.BACKUP_DIR / OLD[0]
    counted = {"public.audit_log": 7, "public.gone": 1, "public.tasks": 3}
    with path.open("wb") as f:
        encrypt(KEY, {**HEADER, "rows": counted}, b"{}", io.BytesIO(PAYLOAD), f)

    @asynccontextmanager
    async def scratch():
        yield dump.DRILL_DB

    monkeypatch.setattr(dump, "scratch_database", scratch)
    monkeypatch.setattr(dump, "_tables", lambda database: ["public.audit_log", "public.tasks"])
    monkeypatch.setattr(dump, "_counts", lambda tables, database: {"public.audit_log": 8, "public.tasks": 2})
    assert await dump.drill(path, KEY) == [("public.audit_log", 7, 8), ("public.gone", 1, 0), ("public.tasks", 3, 2)]


async def test_restore_converts_with_pg_restore_and_commits_in_one_transaction(tools, tmp_path):
    path = tmp_path / "a.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    await dump.restore_from(path, KEY)
    assert tools.restored.read_bytes() == PAYLOAD
    sent = tools.sql_in.read_bytes()
    assert sent == dump.REPLACE_PREFIX + PAYLOAD + b"commit;\n"
    assert sent.startswith(b"begin;\ndrop schema if exists public cascade;")


SERVICE = "clark.core"
ENTRIES = {
    "backup.key": "test-backup-key",
    "key.k1": "sk-test-one",
    "mcp.m.oauth.tokens": '{"a": "test-token"}',
    "cred.site": "test-credential",
}


async def test_keyring_entries_restore_on_a_fresh_keyring_and_a_wrong_key_restores_nothing(
    tools, monkeypatch, tmp_path, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    for name, value in ENTRIES.items():
        keyring.set_password(SERVICE, name, value)
    keyring.set_password(SERVICE, "key.k1", "sk-test-rewritten")  # keyring leaves a stale copy under another target
    keyring.set_password("other.app", "user", "not-ours")
    path = tmp_path / "a.dump.enc"
    await dump.dump_to(path, KEY)
    assert not any(v.encode() in path.read_bytes() for v in [*ENTRIES.values(), "sk-test-rewritten"])

    wrong = use_vault(monkeypatch, FakeCredentials())  # a new machine, and a key that is not the file's
    with pytest.raises(BackupError):
        await dump.restore_from(path, bytes(32))
    assert wrong.store == {} and b"commit" not in (tools.sql_in.read_bytes() if tools.sql_in.exists() else b"")

    use_vault(monkeypatch, FakeCredentials())
    await dump.restore_from(path, KEY)
    expected = {**ENTRIES, "key.k1": "sk-test-rewritten"}
    assert {name: keyring.get_password(SERVICE, name) for name in expected} == expected
    assert json.loads(dump.read_keyring()) == expected  # every entry, and no other service's
    assert tools.sql_in.read_bytes() == dump.REPLACE_PREFIX + PAYLOAD + b"commit;\n"
    shown = caplog.text + "".join(capsys.readouterr())
    assert not any(v in shown for v in expected.values())


def test_damaged_keyring_entries_write_nothing(vault):
    for entries in (b"not json", b"[]", b'{"key.a": "test-a", "key.b": 1}'):
        with pytest.raises(BackupError, match="none were written"):
            dump.write_keyring(entries)
    assert vault.store == {}


def test_a_restore_keeps_the_sign_in_this_computer_has(vault):
    """A refresh token rotates: writing back a spent one ends the hosted session."""
    from clark.device.link import SESSION_KEY

    assert dump.DEVICE_SESSION == SESSION_KEY
    backup = json.dumps({SESSION_KEY: "from-the-backup", "key.k1": "sk-test-one"}).encode()
    dump.write_keyring(backup)  # a new computer: nothing to keep
    assert keyring.get_password(SERVICE, SESSION_KEY) == "from-the-backup"
    keyring.set_password(SERVICE, SESSION_KEY, "live")
    keyring.set_password(SERVICE, "key.k1", "sk-test-two")
    dump.write_keyring(backup)
    assert keyring.get_password(SERVICE, SESSION_KEY) == "live"
    assert keyring.get_password(SERVICE, "key.k1") == "sk-test-one"


def test_a_restore_never_brings_a_tunnel_token(vault):
    """Taking the address over ends the old Main PC's token; one from a backup would also stop setup from asking."""
    backup = json.dumps({"tunnel.token": "ended", "key.k1": "sk-test-one"}).encode()
    dump.write_keyring(backup)
    assert keyring.get_password(SERVICE, "tunnel.token") is None
    keyring.set_password(SERVICE, "tunnel.token", "live")
    dump.write_keyring(backup)
    assert keyring.get_password(SERVICE, "tunnel.token") == "live"
    assert keyring.get_password(SERVICE, "key.k1") == "sk-test-one"


def test_a_restore_keeps_how_this_computer_reaches_its_database(vault):
    """A service key is signed with the secret of the stack it came from."""
    old = {"service_key": "old", "db_url": "old", "db.jwt_secret": "old", "db.roles": '["*"]'}
    dump.write_keyring(json.dumps(old).encode())  # nothing here yet
    assert [keyring.get_password(SERVICE, n) for n in old] == ["old", "old", None, None]
    for name in old:
        keyring.set_password(SERVICE, name, "live")
    dump.write_keyring(json.dumps(old).encode())
    assert [keyring.get_password(SERVICE, n) for n in old] == ["live"] * 4


async def test_restore_never_commits_when_pg_restore_fails(tools, tmp_path):
    path = tmp_path / "a.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    tools.restore_exit = 2
    with pytest.raises(BackupError, match="pg_restore exited with code 2"):
        await dump.restore_from(path, KEY)
    assert b"commit" not in (tools.sql_in.read_bytes() if tools.sql_in.exists() else b"")


async def test_restore_refuses_when_other_schemas_depend_on_ours(tools, monkeypatch, tmp_path):
    monkeypatch.setattr(dump, "_outside_dependents", lambda database: ["view other.v"])
    path = tmp_path / "a.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    with pytest.raises(BackupError, match="depend.*view other.v"):
        await dump.restore_from(path, KEY)
    assert not tools.sql_in.exists() and not tools.restored.exists()


async def test_missing_client_tools_are_named(tools, monkeypatch, tmp_path):
    from clark.common.wsl import SetupError

    def missing(argv):
        raise SetupError(f"{argv[0]} was not found.")

    monkeypatch.setattr(dump, "resolve_exe", missing)
    with pytest.raises(BackupError, match="PostgreSQL client tools.*pg_dump"):
        await dump.dump_to(tmp_path / "x.dump.enc", KEY)
    assert list(tmp_path.glob("x*")) == []


# --- restore (backup/restore.py)


class Entered(Exception):
    pass


@pytest.fixture
def pause_probe(monkeypatch):
    entered = []

    class Probe:
        def __init__(self, db):
            entered.append(db)

        async def __aenter__(self):
            raise Entered

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(backup_restore, "paused", Probe)
    return entered


async def test_restore_refuses_bad_file_before_pausing(tools, pause_probe, tmp_path):
    good = tmp_path / "good.dump.enc"
    with good.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    damaged = tmp_path / "damaged.dump.enc"
    damaged.write_bytes(good.read_bytes()[:-5])
    wrong_key = tmp_path / "wrong.dump.enc"
    with wrong_key.open("wb") as f:
        encrypt(bytes(32), HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    db = FakeDb()
    for bad in (damaged, wrong_key, tmp_path / "missing.dump.enc", tmp_path):
        with pytest.raises(BackupError):
            await backup_restore.restore(db, bad)
    assert pause_probe == []  # `paused` was never entered
    assert tools.restored.exists() is False


async def test_restore_refuses_newer_migration(tools, pause_probe, tmp_path):
    from clark.common.runtime import REPO_ROOT

    newest = max(p.name.split("_")[0] for p in (REPO_ROOT / "supabase" / "migrations").glob("*.sql"))
    newer = tmp_path / "newer.dump.enc"
    with newer.open("wb") as f:
        encrypt(KEY, {**HEADER, "migration": f"{int(newest) + 1:06}"}, b"{}", io.BytesIO(PAYLOAD), f)
    with pytest.raises(BackupError, match="newer"):
        await backup_restore.restore(FakeDb(), newer)
    assert pause_probe == []
    current = tmp_path / "current.dump.enc"
    with current.open("wb") as f:
        encrypt(KEY, {**HEADER, "migration": newest}, b"{}", io.BytesIO(PAYLOAD), f)
    with pytest.raises(Entered):  # a file at the repository's own migration goes on to pause
        await backup_restore.restore(FakeDb(), current)
    assert len(pause_probe) == 1


async def test_restore_refuses_migration_before_the_squash(tools, pause_probe, tmp_path):
    """A backup older than the repository's first migration (a version squashed away) is refused, with what to do."""
    oldest = backup_restore.repo_migrations()[0]
    older = tmp_path / "older.dump.enc"
    with older.open("wb") as f:
        encrypt(KEY, {**HEADER, "migration": f"{int(oldest) - 1:06}"}, b"{}", io.BytesIO(PAYLOAD), f)
    with pytest.raises(BackupError, match="Restore it with the Clark release before the squash"):
        await backup_restore.restore(FakeDb(), older)
    assert pause_probe == []
    first = tmp_path / "first.dump.enc"
    with first.open("wb") as f:
        encrypt(KEY, {**HEADER, "migration": oldest}, b"{}", io.BytesIO(PAYLOAD), f)
    with pytest.raises(Entered):  # the first migration itself goes on to pause
        await backup_restore.restore(FakeDb(), first)


async def test_restore_runs_inside_the_pause_then_migrates_and_audits(tools, monkeypatch, tmp_path):
    events = []

    class Pause:
        def __init__(self, db):
            pass

        async def __aenter__(self):
            events.append("pause")

        async def __aexit__(self, *exc):
            events.append("resume")
            return False

    async def restore_from(path, key):
        events.append("restore")

    monkeypatch.setattr(backup_restore, "paused", Pause)
    monkeypatch.setattr(backup_restore.dump, "restore_from", restore_from)
    monkeypatch.setattr(backup_restore, "_apply_migrations", lambda: events.append("migrate"))
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: SimpleNamespace(mode="local")))
    path = tmp_path / "ok.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    db = FakeDb()
    await backup_restore.restore(db, path)
    assert events == ["pause", "restore", "migrate", "resume"]
    assert [(a, t, d["result"]) for a, t, d in db.audits] == [("backup.restore", "ok.dump.enc", "ok")]


async def test_cancel_during_restore_waits_for_it_before_resuming(monkeypatch, tmp_path):
    events, gate = [], asyncio.Event()

    class Pause:
        def __init__(self, db):
            pass

        async def __aenter__(self):
            events.append("pause")

        async def __aexit__(self, *exc):
            events.append("resume")
            return False

    async def restore_from(path, key):
        events.append("restore start")
        await gate.wait()
        events.append("restore end")

    monkeypatch.setattr(backup_restore, "paused", Pause)
    monkeypatch.setattr(backup_restore.dump, "restore_from", restore_from)
    monkeypatch.setattr(backup_restore.dump, "load_key", lambda: KEY)
    monkeypatch.setattr(backup_restore, "_apply_migrations", lambda: events.append("migrate"))
    path = tmp_path / "ok.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    db = FakeDb()
    task = asyncio.create_task(backup_restore.restore(db, path))
    while "restore start" not in events:
        if task.done():  # refused before the restore: fail with its error instead of waiting
            raise AssertionError(task.exception())
        await asyncio.sleep(0.01)
    assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN  # no second Ctrl+C reaches asyncio.run meanwhile
    task.cancel()  # Ctrl+C
    await asyncio.sleep(0.05)
    task.cancel()  # and a second cancel
    await asyncio.sleep(0.05)
    assert "resume" not in events and not task.done()  # Clark stays paused while pg_restore runs
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["pause", "restore start", "restore end", "migrate", "resume"]
    assert signal.getsignal(signal.SIGINT) != signal.SIG_IGN  # put back
    assert [(a, d["result"], d["interrupted"]) for a, _, d in db.audits] == [("backup.restore", "ok", True)]


# --- the pause (backup/pause.py): the PowerShell and process calls are recorded, never run


@pytest.fixture
def pause_calls(monkeypatch):
    calls = []

    async def ps(script):
        calls.append(script)

    async def sleep(seconds):
        calls.append(f"sleep {seconds}")

    monkeypatch.setattr(pause, "_ps", ps)
    monkeypatch.setattr(pause, "_sleep", sleep)
    monkeypatch.setattr(pause, "_keepalive_start", lambda: calls.append("keepalive start") or "keep")
    monkeypatch.setattr(pause, "_keepalive_stop", lambda keep: calls.append(f"keepalive stop {keep}"))
    return calls


async def test_paused_resumes_on_error(pause_calls):
    with pytest.raises(RuntimeError, match="boom"):
        async with pause.paused(FakeDb()):
            pause_calls.append("body")
            raise RuntimeError("boom")
    kinds = [c.split()[0] for c in pause_calls]
    assert kinds[0] == "keepalive" and "Disable-ScheduledTask" in pause_calls[1]
    # stops the others, not itself
    assert f"-ne {os.getpid()}" in pause_calls[2] and r"-match '-m\s+clark\.'" in pause_calls[2]
    assert "body" in pause_calls
    tail = pause_calls[pause_calls.index("body") + 1 :]
    assert "Enable-ScheduledTask" in tail[0] and "Start-ScheduledTask" in tail[1] and tail[2] == "keepalive stop keep"


def test_the_pause_spares_the_restore_and_its_launcher():
    """PowerShell runs the real filter over a made-up process list. A venv's python.exe stays above the interpreter as
    a launcher with the same command line, and the restore ends with it. Windows keeps a command line as typed."""
    lines = {
        1: "python -m clark.backup restore x.dump.enc",
        2: "python -m clark.backup  restore x.dump.enc",
        3: "python -m  clark.backup restore x.dump.enc",
        4: "python -m clark.setup own-secret",
        5: "python -m clark.setup own-secret-undo",
        11: "python -m clark.nothing",
        12: "python -m  clark.nothing",
        13: "python -m clark.backup dump",
        14: "python -m clark.setup install",
        21: "python -m other.module",
    }
    fakes = "; ".join(
        f"[pscustomobject]@{{ Name = 'python.exe'; ProcessId = {pid}; CommandLine = '{line}' }}"
        for pid, line in lines.items()
    )
    script = f"function Get-CimInstance {{ {fakes} }}; {pause._others()} | ForEach-Object {{ $_.ProcessId }}"
    listed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert {int(pid) for pid in listed.split()} == {11, 12, 13, 14}


async def test_paused_resumes_even_when_enable_fails(pause_calls, monkeypatch):
    async def ps(script):
        pause_calls.append(script)
        if "Enable-ScheduledTask" in script:
            raise OSError("no")

    monkeypatch.setattr(pause, "_ps", ps)
    with pytest.raises(pause.PauseError, match="Enable-ScheduledTask"):
        async with pause.paused(FakeDb()):
            pass
    assert any("Start-ScheduledTask" in c for c in pause_calls) and pause_calls[-1] == "keepalive stop keep"


async def test_paused_waits_for_a_stale_supervisor_heartbeat(pause_calls):
    now = datetime(2026, 12, 11, 12, 0)

    class Db(FakeDb):
        reads = 0

        async def select(self, table, **eq):
            Db.reads += 1  # fresh on the first two reads, stale on the third
            age = 5 if Db.reads < 3 else 3 * proc.HEARTBEAT_SECONDS + 1
            return [{"at": (now - timedelta(seconds=age)).isoformat()}]

        async def rpc(self, name, **args):
            return now.isoformat()

    async with pause.paused(Db()):
        pass
    assert Db.reads == 3 and sum(c.startswith("sleep") for c in pause_calls) == 2


async def test_paused_goes_on_when_the_db_does_not_answer(pause_calls):
    class Down(FakeDb):
        async def select(self, table, **eq):
            raise OSError("down")

    async with pause.paused(Down()):
        pass
    assert not any(c.startswith("sleep") for c in pause_calls)


async def test_paused_refuses_when_the_supervisor_keeps_beating(pause_calls):
    now = datetime(2026, 12, 11, 12, 0)

    class Alive(FakeDb):
        async def select(self, table, **eq):
            return [{"at": now.isoformat()}]

        async def rpc(self, name, **args):
            return now.isoformat()

    with pytest.raises(pause.PauseError, match="heartbeat"):
        async with pause.paused(Alive()):
            pytest.fail("the body must not run")
    assert any("Start-ScheduledTask" in c for c in pause_calls)  # and it still resumed


# --- status, setup and the key


async def test_status_shows_last_backup(monkeypatch):
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: SimpleNamespace(mode="hosted")))
    assert "Last backup: never" in render(await snapshot(FakeDb(), ["supervisor"]))
    at = (datetime.now().astimezone() - timedelta(hours=5, minutes=3)).isoformat()
    shown = render(await snapshot(FakeDb(heartbeats=[{"kind": "backup", "id": "last", "at": at}]), ["supervisor"]))
    assert "Last backup: 5 hours ago" in shown


def test_setup_makes_the_backup_key_once(monkeypatch, capsys):
    store = {}
    monkeypatch.setattr(setup_run.keyring, "get_password", lambda service, name: store.get((service, name)))
    monkeypatch.setattr(
        setup_run.keyring, "set_password", lambda service, name, value: store.update({(service, name): value})
    )
    setup_run.store_backup_key()
    first = store[("clark.core", "backup.key")]
    assert len(key_from_text(first)) == 32
    setup_run.store_backup_key()
    assert store[("clark.core", "backup.key")] == first
    assert first not in capsys.readouterr().out  # only the name is printed


def test_list_reads_headers_without_the_key(monkeypatch, tmp_path):
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path)
    with (tmp_path / OLD[0]).open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    (tmp_path / OLD[1]).write_bytes(b"garbage")
    listed = {b["name"]: b for b in backup_restore.backups()}
    assert listed[OLD[0]]["migration"] == HEADER["migration"] and listed[OLD[1]]["unreadable"]
    assert backup_restore.path_of(OLD[0]).name == OLD[0]
    for bad in ("../x", "clark-missing.dump.enc", "other.txt"):
        with pytest.raises(BackupError):
            backup_restore.path_of(bad)


# --- the real tools (db-marked): the test stack's database, a throwaway key, the scratch database


@pytest.mark.db
async def test_real_dump_and_drill_match_every_table(db, tmp_path):
    key = os.urandom(32)
    path = tmp_path / "clark-test.dump.enc"
    await dump.dump_to(path, key)
    await db.rpc("audit_write", p_action="test.after_dump", p_target=None, p_details={})  # Clark writes on
    assert not path.with_suffix(".partial").exists()
    with path.open("rb") as f:
        header = read_header(f)
    newest = (
        await asyncio.to_thread(dump._psql, "select max(version) from supabase_migrations.schema_migrations")
    ).strip()
    assert header["migration"] == newest and header["mode"] == "local"
    rows = await dump.drill(path, key)
    names = {t for t, _, _ in rows}
    assert {"public.agents", "public.audit_log", "public.settings", "supabase_migrations.schema_migrations"} <= names
    assert [(t, made, restored) for t, made, restored in rows if made is None or restored < made] == []
    left = await asyncio.to_thread(dump._psql, "select count(*) from pg_database where datname = 'clark_drill'")
    assert left.strip() == "0"  # the scratch database is dropped


@pytest.mark.db
async def test_real_restore_replaces_schemas_that_gained_objects(db, tmp_path):
    """The real restore path on the scratch database: a backup older than a migration that added a table (here with a
    foreign key to an archived table, which blocks any `--clean`) restores, the newer table is gone, the realtime
    publication keeps its tables, and a view of another schema over public is refused."""
    key = os.urandom(32)
    path = tmp_path / "clark-test.dump.enc"
    await dump.dump_to(path, key)
    # Clark's own database would not be refused
    assert await asyncio.to_thread(dump._outside_dependents, "postgres") == []

    def sql(query):
        return dump._psql(query, database=dump.DRILL_DB, user=dump.ADMIN).strip()

    async with dump.scratch_database() as name:
        assert name == dump.DRILL_DB
        await dump._restore(path, key, name)
        before = sql("select count(*) from public.agents")
        sql("create publication supabase_realtime for table public.agents, public.settings")
        sql("create table public.newer_migration (agent uuid references public.agents (id))")
        await dump._restore(path, key, name)
        assert sql("select to_regclass('public.newer_migration') is null") == "t"
        assert sql("select count(*) from public.agents") == before
        members = sql(
            "select string_agg(tablename, ',' order by tablename) from pg_publication_tables "
            "where pubname = 'supabase_realtime'"
        )
        assert members == "agents,settings"
        sql("create schema other")
        sql("create view other.agents_view as select id from public.agents")
        with pytest.raises(BackupError, match="depend.*agents_view"):
            await dump._restore(path, key, name)
        assert sql("select to_regclass('other.agents_view') is not null") == "t"  # nothing was touched
        assert sql("select count(*) from public.agents") == before
    assert dump._psql("select count(*) from pg_database where datname = 'clark_drill'").strip() == "0"


async def test_paused_resume_survives_a_cancel_while_resuming(pause_calls, monkeypatch):
    release = asyncio.Event()

    async def ps(script):
        pause_calls.append(script)
        if "Enable-ScheduledTask" in script:
            await release.wait()

    monkeypatch.setattr(pause, "_ps", ps)

    async def run():
        async with pause.paused(FakeDb()):
            await asyncio.sleep(3600)

    task = asyncio.ensure_future(run())
    await asyncio.sleep(0.05)  # in the body
    task.cancel()
    await asyncio.sleep(0.05)  # in Enable
    task.cancel()  # a second cancel meanwhile
    await asyncio.sleep(0.05)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any("Start-ScheduledTask" in c for c in pause_calls) and pause_calls[-1] == "keepalive stop keep"


async def test_a_restore_whose_migrations_fail_leaves_clark_paused(tools, monkeypatch, tmp_path):
    """The database is the backup's old one: Clark must not run on it."""
    ran, told = [], []

    async def ps(script):
        ran.append(script.split()[0])

    async def restore_from(path, key):
        pass

    async def silent(db):
        pass

    async def tell(text):
        told.append(text)

    def fail():
        raise SetupError("Step failed with exit code 1: Applying migrations.")

    monkeypatch.setattr(pause, "_ps", ps)
    monkeypatch.setattr(pause, "_keepalive_start", lambda: None)
    monkeypatch.setattr(pause, "_wait_for_silence", silent)
    monkeypatch.setattr(backup_restore.dump, "restore_from", restore_from)
    monkeypatch.setattr(backup_restore, "apply_migrations", fail)
    monkeypatch.setattr(backup_restore, "tell_owner", tell)
    path = tmp_path / "ok.dump.enc"
    with path.open("wb") as f:
        encrypt(KEY, HEADER, b"{}", io.BytesIO(PAYLOAD), f)
    db = FakeDb()
    with pytest.raises(BackupError, match="paused"):
        await backup_restore.restore(db, path)
    assert "Enable-ScheduledTask" not in ran and "Start-ScheduledTask" not in ran
    assert db.audits[-1][2]["result"] == "failed"
    assert len(told) == 1 and "paused" in told[0]


@pytest.mark.db
async def test_real_restore_into_a_cluster_without_the_process_roles(db, tmp_path):
    """The archive holds the grants to the clark_* roles and not the roles. They are put aside by name, as on a new
    computer; the restore makes its own."""
    roles = ("clark_mcp_host", "clark_screen", "clark_agent", "clark_core")

    def sql(query, database="postgres"):
        return dump._psql(query, database=database, user=dump.ADMIN).strip()

    sql(dump.ROLES_SQL + "grant select on public.settings to clark_agent")
    path, key = tmp_path / "clark-test.dump.enc", os.urandom(32)
    await dump.dump_to(path, key)
    async with dump.scratch_database() as name:
        sql("; ".join(f"alter role {r} rename to {r}_aside" for r in roles))
        try:
            await dump._restore(path, key, name)
            for r in roles:
                assert sql(f"select rolbypassrls and not rolcanlogin from pg_roles where rolname = '{r}'") == "t"
                assert sql(f"select pg_has_role('authenticator', '{r}', 'set')") == "t"
                assert sql(f"select has_schema_privilege('{r}', 'extensions', 'usage')", name) == "t"
            assert sql("select has_table_privilege('clark_agent', 'public.settings', 'select')", name) == "t"
            dump._psql(dump.ROLES_SQL, database=name)  # as a migration runs it: `postgres` did not make these roles
            assert sql("select has_table_privilege('clark_agent', 'public.mem_clients', 'select')", name) == "f"
        finally:
            dump._psql(f"drop database {name} with (force)")  # what the new roles were granted goes with it
            sql("; ".join(f"drop role if exists {r}; alter role {r}_aside rename to {r}" for r in roles))


def test_a_restore_and_the_migration_make_the_same_roles():
    from clark.common.runtime import REPO_ROOT

    migration = REPO_ROOT / "supabase" / "migrations" / "010000_v1_0_0.sql"
    assert dump.ROLES_SQL in migration.read_text(encoding="utf-8")
