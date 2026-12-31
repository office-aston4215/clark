"""The database side of backups: pg_dump into an encrypted file, pg_restore from one, the drill, pruning.

Local: the tools run inside the Supabase database container (`wsl.exe ... docker exec supabase_db_clark`).
Hosted: pg_dump, pg_restore and psql from the PC's PATH against `db_url`.

Checked against the real container (PostgreSQL 17.12): `pg_dump -Fc --schema=...` of public and supabase_migrations,
as `postgres`. `pg_restore` has to run as `supabase_admin`: the archive carries `ALTER DEFAULT PRIVILEGES FOR ROLE
supabase_admin`, which `postgres` (not a superuser) is refused. `--clean` is not used: it cannot drop a schema that a
newer migration added objects to, and `DROP TRIGGER IF EXISTS` fails on a missing table. The restore is `pg_restore -f
-` into one psql transaction that drops both schemas with cascade first (`_restore_sync`)."""

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import tempfile
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import keyring
from win32ctypes.pywin32 import pywintypes, win32cred  # what keyring's Windows backend uses

from clark.backup.crypt import FORMAT, BackupError, decrypt, encrypt, key_from_text, read_header
from clark.common.config import BACKUP_KEY, KEYRING_SERVICE, Config
from clark.common.runtime import DATA_ROOT
from clark.common.wsl import DB_CONTAINER, DISTRO, SetupError, exe_cwd, resolve_exe
from clark.external.tunnel import TOKEN_KEY
from clark.kernel.audit import audit
from clark.kernel.db import JWT_SECRET, ROLES_ON, Db

log = logging.getLogger(__name__)

BACKUP_DIR = DATA_ROOT / "backups"
SCHEMAS = ("public", "supabase_migrations")
DRILL_DB = "clark_drill"
ADMIN = "supabase_admin"  # pg_restore's role, see the module note
PUBLICATION = "supabase_realtime"  # not in the archive; dropping its tables leaves it
DEVICE_SESSION = "device.session"  # clark.device.link.SESSION_KEY: this computer's sign-in, whose refresh token rotates
# How this computer reaches its database now: a backup's are of the stack it was made on.
OWN = (DEVICE_SESSION, "db_url", "service_key")
TOOLS_MISSING = "The PostgreSQL client tools (pg_dump, pg_restore, psql) were not found on PATH ({}); install them."


def load_key() -> bytes:
    text = keyring.get_password(KEYRING_SERVICE, BACKUP_KEY)
    if not text:
        raise BackupError("There is no backup key in keyring. Run setup, or import the key on Settings → Backup.")
    return key_from_text(text)


def read_keyring() -> bytes:
    """Every keyring entry of service `clark.core` as JSON {name: value}. The names come from Credential Manager:
    keyring keeps one entry under the target `clark.core` and the others under `<name>@clark.core`."""
    try:
        found = win32cred.CredEnumerate()
    except pywintypes.error as e:
        if e.winerror != 1168:  # not found: the store is empty
            raise
        found = []
    names = {c["UserName"] for c in found if c["TargetName"] in (KEYRING_SERVICE, f"{c['UserName']}@{KEYRING_SERVICE}")}
    entries = {name: keyring.get_password(KEYRING_SERVICE, name) for name in sorted(names)}
    return json.dumps({name: value for name, value in entries.items() if value is not None}).encode()


def write_keyring(entries: bytes) -> None:
    """Writes back what `read_keyring` returned; entries not in it are left as they are. Nothing is written unless
    every entry is a name and a text value. A sign-in this computer has now stays: the backup's refresh token is
    spent, and using it again ends the hosted session. So do its database keys, and the secret that signs them never
    comes from a backup: the stack here has its own. Nor does a tunnel token: another Main PC may have ended it, and
    setup asks for a new one."""
    try:
        found = json.loads(entries)
    except ValueError:
        found = None
    if not isinstance(found, dict) or not all(isinstance(v, str) for v in found.values()):
        raise BackupError("The keyring entries in the backup are damaged; none were written.")
    for name, value in found.items():
        if name in (JWT_SECRET, ROLES_ON, TOKEN_KEY) or (name in OWN and keyring.get_password(KEYRING_SERVICE, name)):
            continue
        keyring.set_password(KEYRING_SERVICE, name, value)


def _argv(
    tool: str, *args: str, database: str = "postgres", user: str = "postgres", stdin: bool = False, connect: bool = True
) -> list[str]:
    """`connect=False`: a tool that only converts (`pg_restore -f -`) and must not be given a database."""
    cfg = Config.load()
    if cfg.mode == "local":
        # Config.load validates the isolated profile first. Native dump/restore tools must follow
        # that same target instead of silently falling back to the installed container.
        container = "supabase_db_clark-test" if os.environ.get("CLARK_TEST_PROFILE") else DB_CONTAINER
        inside = [tool, "-U", user, *(["-d", database] if connect else []), *args]
        return [
            "wsl.exe",
            "-d",
            DISTRO,
            "-u",
            "root",
            "--exec",
            "/usr/bin/docker",
            "exec",
            *(["-i"] if stdin else []),
            container,
            *inside,
        ]
    if database != "postgres":
        raise BackupError("The scratch database is only available on the Local stack.")
    return [tool, *(["-d", cfg.db_url] if connect else []), *args]  # the role is in the URL


def _start(argv: list[str], **kw) -> subprocess.Popen:
    try:
        exe = resolve_exe(argv)
    except SetupError as e:
        raise BackupError(TOOLS_MISSING.format(e)) from None
    try:
        return subprocess.Popen(exe, cwd=exe_cwd(argv), creationflags=subprocess.CREATE_NO_WINDOW, **kw)
    except OSError as e:
        raise BackupError(f"{argv[0]} could not start ({type(e).__name__}).") from None


def _io(stream: IO[bytes] | None) -> IO[bytes]:
    assert stream is not None  # opened with PIPE
    return stream


def _tail(err: IO[bytes]) -> str:
    err.seek(0)
    return err.read().decode("utf-8", errors="replace").strip()[-400:]


def _psql(sql: str, database: str = "postgres", user: str = "postgres") -> str:
    """One statement's output (tuples only, unaligned). The result is the last statement's when there are several."""
    with tempfile.TemporaryFile() as err:
        proc = _start(
            _argv("psql", "-v", "ON_ERROR_STOP=1", "-tAc", sql, database=database, user=user),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err,
        )
        out = proc.communicate()[0].decode("utf-8", errors="replace")
        if proc.returncode != 0:
            raise BackupError(f"psql exited with code {proc.returncode}: {_tail(err)}")
    return out


def _header() -> dict:
    return {
        "format": FORMAT,
        "migration": _psql("select max(version) from supabase_migrations.schema_migrations").strip(),
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": Config.load().mode,
        # What the drill compares with. ponytail: counted just before pg_dump's own snapshot, so rows deleted in
        # between show as missing; share one exported snapshot if that ever happens.
        "rows": _counts(_tables("postgres"), "postgres"),
    }


def backup_name(now: datetime | None = None) -> str:
    return f"clark-{(now or datetime.now(UTC)):%Y%m%dT%H%M%SZ}.dump.enc"


def _dump(partial: Path, key: bytes, header: dict, entries: bytes) -> None:
    partial.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as err:
        proc = _start(
            _argv("pg_dump", "-Fc", *(f"--schema={s}" for s in SCHEMAS)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err,
        )
        try:
            with partial.open("wb") as out:
                encrypt(key, header, entries, _io(proc.stdout), out)
                out.flush()
                os.fsync(out.fileno())
            code = proc.wait()
            if code != 0:  # encrypt read to the end of whatever pg_dump printed before failing
                raise BackupError(f"pg_dump exited with code {code}: {_tail(err)}")
        except BaseException:
            proc.kill()
            proc.wait()
            partial.unlink(missing_ok=True)
            raise
        finally:
            _io(proc.stdout).close()


async def dump_to(path: Path, key: bytes) -> None:
    """The encrypted dump and keyring entries at `path`; written as `.partial` and renamed once pg_dump succeeded.
    Nothing else is touched."""
    partial = path.with_suffix(".partial")
    header = await asyncio.to_thread(_header)
    entries = await asyncio.to_thread(read_keyring)
    await asyncio.to_thread(_dump, partial, key, header, entries)
    os.replace(partial, path)


def verify(path: Path, key: bytes) -> dict:
    """Decrypts the whole file without keeping the data; its header, or BackupError."""
    with path.open("rb") as f:
        return decrypt(key, f, None)[0]


# Roles belong to the cluster: the archive holds their grants, not them, and a grant to a role that is missing ends the
# restore. The same statement as in migration 010000_v1_0_0.sql. The extensions schema is not in the
# archive either.
ROLES_SQL = """do $$
declare r text;
begin
  foreach r in array array['clark_mcp_host', 'clark_screen', 'clark_agent', 'clark_core'] loop
    if not exists (select from pg_roles where rolname = r) then
      execute format('create role %I nologin noinherit bypassrls', r);
      execute format('grant %I to authenticator', r);  -- here: only its maker may grant it
    end if;
    execute format('grant usage on schema extensions to %I', r);
  end loop;
end $$;
"""
REPLACE_PREFIX = (
    b"begin;\ndrop schema if exists public cascade;\ndrop schema if exists supabase_migrations cascade;\n"
    + ROLES_SQL.encode()
)
OUTSIDE_DEPENDENTS = """
with inside as (select oid from pg_namespace where nspname in ('public', 'supabase_migrations')),
refs as (
  select 'pg_class'::regclass::oid as cls, oid from pg_class where relnamespace in (select oid from inside)
  union all select 'pg_proc'::regclass::oid, oid from pg_proc where pronamespace in (select oid from inside)
  union all select 'pg_type'::regclass::oid, oid from pg_type where typnamespace in (select oid from inside))
select distinct pg_describe_object(d.classid, d.objid, 0)
from pg_depend d join refs r on r.cls = d.refclassid and r.oid = d.refobjid
where d.deptype in ('n', 'a') and (
  (d.classid = 'pg_class'::regclass and (select relnamespace from pg_class where oid = d.objid) not in (select oid from inside))
  or (d.classid = 'pg_proc'::regclass and (select pronamespace from pg_proc where oid = d.objid) not in (select oid from inside))
  or (d.classid = 'pg_type'::regclass and (select typnamespace from pg_type where oid = d.objid) not in (select oid from inside))
  or (d.classid = 'pg_rewrite'::regclass and (select c.relnamespace from pg_rewrite w join pg_class c on c.oid = w.ev_class
        where w.oid = d.objid) not in (select oid from inside))
  or (d.classid = 'pg_trigger'::regclass and (select c.relnamespace from pg_trigger t join pg_class c on c.oid = t.tgrelid
        where t.oid = d.objid) not in (select oid from inside))
  or (d.classid = 'pg_constraint'::regclass and (select c.relnamespace from pg_constraint k join pg_class c on c.oid = k.conrelid
        where k.oid = d.objid) not in (select oid from inside)))
order by 1
""".replace("\n", " ")


def _outside_dependents(database: str) -> list[str]:
    """Objects outside public and supabase_migrations that depend on objects inside them: `drop schema ... cascade`
    would reach them (a view or trigger of another schema, say), so the restore refuses instead."""
    return [line for line in _psql(OUTSIDE_DEPENDENTS, database, ADMIN).splitlines() if line]


def _restore_sync(path: Path, key: bytes, database: str) -> bytes:
    """Replaces public and supabase_migrations, atomically: `pg_restore -f -` turns the archive into SQL, which goes
    into one psql transaction that starts with `drop schema ... cascade` (a plain `--clean` cannot drop a schema that a
    newer migration added objects to). `commit` is sent only after pg_restore ended well: a dead converter or a failed
    statement never commits, the connection simply closes and the transaction rolls back. Returns the file's keyring
    entries."""
    with tempfile.TemporaryFile() as conv_err, tempfile.TemporaryFile() as sql_err:
        conv = _start(
            _argv("pg_restore", "-f", "-", user=ADMIN, stdin=True, connect=False),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=conv_err,
        )
        try:
            sql = _start(
                _argv("psql", "-v", "ON_ERROR_STOP=1", "-q", "-f", "-", database=database, user=ADMIN, stdin=True),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=sql_err,
            )
        except BaseException:
            conv.kill()
            conv.wait()
            raise

        sql_in, conv_in, conv_out = _io(sql.stdin), _io(conv.stdin), _io(conv.stdout)

        def pump() -> None:
            sending = True
            try:
                sql_in.write(REPLACE_PREFIX)
            except OSError:
                sending = False
            for block in iter(lambda: conv_out.read(64 * 1024), b""):  # always drained: pg_restore must not block
                if sending:
                    try:
                        sql_in.write(block)
                    except OSError:  # psql stopped (ON_ERROR_STOP): its exit code and message say why
                        sending = False

        pumping = threading.Thread(target=pump)
        pumping.start()
        try:
            entries = b"{}"
            try:
                with path.open("rb") as src:
                    entries = decrypt(key, src, conv_in)[1]
                conv_in.close()
            except BrokenPipeError:
                pass  # pg_restore stopped reading: its exit code and message below say why
            pumping.join()
            code = conv.wait()
            if code != 0:
                raise BackupError(f"pg_restore exited with code {code}: {_tail(conv_err)}")
            with contextlib.suppress(OSError):  # psql already gone: its exit code below says why
                sql_in.write(b"commit;\n")
                sql_in.close()
            code = sql.wait()
            if code != 0:
                raise BackupError(
                    f"psql exited with code {code} while restoring (nothing was changed): {_tail(sql_err)}"
                )
            return entries
        except BaseException:
            for proc in (conv, sql):  # no commit was sent: the transaction rolls back
                proc.kill()
                proc.wait()
            pumping.join()
            raise
        finally:
            for pipe in (conv_in, conv_out, sql_in):
                with contextlib.suppress(OSError):
                    pipe.close()


def _publication_tables(database: str) -> list[str]:
    out = _psql(
        f"select tablename from pg_publication_tables where pubname = '{PUBLICATION}' and schemaname = 'public' "
        "order by 1",
        database,
        ADMIN,
    )
    return out.split()


def _readd_to_publication(tables: list[str], database: str) -> None:
    if not tables:
        return
    names = ",".join(tables)
    _psql(
        "do $$ declare t text; begin foreach t in array string_to_array('" + names + "', ',') loop begin "
        f"execute format('alter publication {PUBLICATION} add table public.%I', t); "
        "exception when duplicate_object or undefined_table then null; end; end loop; end $$",
        database,
        ADMIN,
    )


async def _restore(path: Path, key: bytes, database: str) -> bytes:
    if blockers := await asyncio.to_thread(_outside_dependents, database):
        raise BackupError(
            "Not restoring: objects outside public and supabase_migrations depend on them: " + ", ".join(blockers[:5])
        )
    members = await asyncio.to_thread(_publication_tables, database)  # table names from pg_tables: no quote in them
    entries = await asyncio.to_thread(_restore_sync, path, key, database)
    await asyncio.to_thread(_readd_to_publication, members, database)
    return entries


async def restore_from(path: Path, key: bytes) -> None:
    """Over the live database: both schemas replaced in one transaction, all or nothing. The caller has verified the
    file and paused Clark (`backup.pause`). The realtime publication, which the archive does not hold, is rebuilt from
    what it listed before; PostgREST is told to read the schema again. The keyring entries are written back only after
    the transaction committed."""
    entries = await _restore(path, key, "postgres")
    await asyncio.to_thread(_psql, "notify pgrst, 'reload schema'", "postgres", ADMIN)
    await asyncio.to_thread(write_keyring, entries)


@asynccontextmanager
async def scratch_database() -> AsyncIterator[str]:
    """An empty database `clark_drill` in the same Postgres with the live database's extensions, dropped on exit."""
    live_extensions = (
        await asyncio.to_thread(
            _psql, "select extname from pg_extension where extnamespace = 'extensions'::regnamespace order by 1"
        )
    ).split()

    def drop() -> None:
        _psql(f"drop database if exists {DRILL_DB} with (force)")

    await asyncio.to_thread(drop)
    try:
        await asyncio.to_thread(_psql, f"create database {DRILL_DB}")
        await asyncio.to_thread(_psql, "create schema if not exists extensions", DRILL_DB)
        for name in live_extensions:
            await asyncio.to_thread(_psql, f'create extension if not exists "{name}" schema extensions', DRILL_DB)
        yield DRILL_DB
    finally:
        await asyncio.to_thread(drop)


def _tables(database: str) -> list[str]:
    """Every table of the dumped schemas, as schema.table."""
    return _psql(
        "select schemaname || '.' || tablename from pg_tables where schemaname in "
        f"({', '.join(repr(s) for s in SCHEMAS)}) order by 1",
        database,
    ).split()


def _counts(tables: list[str], database: str) -> dict[str, int]:
    query = " union all ".join(f"select '{t}', count(*) from {t}" for t in tables)
    return {name: int(n) for name, n in (line.split("|") for line in _psql(query, database).splitlines() if line)}


async def drill(path: Path, key: bytes) -> list[tuple[str, int | None, int]]:
    """Restores `path` into the scratch database and returns (table, its rows when the backup was made, restored rows)
    for every table; None when the file is from before the counts were kept. Not compared with the live tables: Clark
    writes on after a backup. The scratch database is dropped whatever happens."""
    with path.open("rb") as f:
        made = read_header(f).get("rows") or {}  # authenticated by the restore below
    async with scratch_database() as name:
        await _restore(path, key, name)
        restored = await asyncio.to_thread(_counts, await asyncio.to_thread(_tables, name), name)
    return [(t, made.get(t), restored.get(t, 0)) for t in sorted({*made, *restored})]


def prune(folder: Path, keep: int, protect: Path | None = None, spare: Path | None = None) -> list[Path]:
    """Deletes all but the newest `keep` (at least 1) backup files; their names sort by time. `protect` (the file just
    written) counts as the newest whatever its name says: a clock that ran ahead once must not get a new backup deleted
    right after it was made. `spare` is neither counted nor deleted: the file about to be restored. Returns what it
    deleted."""
    files = sorted(p for p in folder.glob("clark-*.dump.enc") if p not in (protect, spare))
    if protect is not None:
        files.append(protect)
    gone = files[: max(len(files) - max(keep, 1), 0)]
    for path in gone:
        path.unlink()
    return gone


async def run_backup(db: Db, spare: Path | None = None) -> Path:
    """Dumps, encrypts, decrypts the new file end to end, then prunes to `backup.keep`; writes the audit row and, on
    success, heartbeat backup/last. A failure deletes nothing (the new file stays too) and is raised after its audit
    row; `system`'s timer tells Core once. `spare`: a file the pruning leaves alone."""
    path = BACKUP_DIR / backup_name()
    stage = "dump"
    try:
        key = load_key()
        await dump_to(path, key)
        stage = "check"  # from here on the file is in the folder: Settings must know that it failed
        await asyncio.to_thread(verify, path, key)
        stage = "prune"
        prune(BACKUP_DIR, await db.setting("backup.keep"), protect=path, spare=spare)
    except Exception as e:
        await audit(db, "backup.run", path.name, {"result": "failed", "stage": stage, "error": str(e)[:300]})
        raise
    await audit(db, "backup.run", path.name, {"result": "ok"})
    try:
        await db.upsert("heartbeats", {"kind": "backup", "id": "last", "at": "now"})
    except Exception:  # the backup is made; Home just shows the older time
        log.exception("writing the backup heartbeat failed")
    return path
