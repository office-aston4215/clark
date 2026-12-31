"""A restore: `python -m clark.backup restore FILE`, started by `ui-api`'s
`backup.restore` as a process of its own, because the pause stops every other Clark process (`ui-api` and the
Supervisor included). It verifies the whole file and its migration first; only then pauses Clark, restores, migrates
and resumes. The outcome is the `backup.restore` audit row. When the migrations fail, the database is the backup's old
one: Clark stays paused, and the owner is told on this computer."""

import asyncio
import logging
import signal
from pathlib import Path

from clark.backup import dump
from clark.backup.crypt import BackupError, read_header
from clark.backup.pause import StayPaused, paused
from clark.common.runtime import REPO_ROOT
from clark.device.overlay import tell_owner
from clark.external.stack import apply_migrations
from clark.kernel.audit import audit

log = logging.getLogger("clark.backup")

STAYS_PAUSED = (
    "The backup is restored, but its database could not be brought up to this version. Clark stays paused: "
    "run Clark's setup again and choose Repair."
)


class NotMigrated(BackupError, StayPaused):
    pass


def before_squash(version: str, oldest: str) -> bool:
    """Squashed into the repository's `oldest`: an earlier release (two digits a part: 1.0.0 is 010000), or a time (14
    digits), as versions were before 0.9.0."""
    return len(version) > len(oldest) or version < oldest


def repo_migrations() -> list[str]:
    return sorted(p.name.split("_")[0] for p in (REPO_ROOT / "supabase" / "migrations").glob("*.sql"))


def backups() -> list[dict]:
    """The backup files, newest first, with their headers (no key needed); an unreadable one says so."""
    out = []
    for path in sorted(dump.BACKUP_DIR.glob("clark-*.dump.enc"), reverse=True):
        try:
            with path.open("rb") as f:
                header = read_header(f)
            info = {"created_at": header["created_at"], "migration": header["migration"], "mode": header["mode"]}
        except (OSError, BackupError, KeyError):
            info = {"unreadable": True}
        out.append({"name": path.name, "bytes": path.stat().st_size, **info})
    return out


def path_of(name: str) -> Path:
    """A backup file by its name as `backups` lists it; nothing outside the backup folder."""
    path = dump.BACKUP_DIR / name
    if path.name != name or not path.name.startswith("clark-") or not path.is_file():
        raise BackupError(f"There is no backup {name!r}.")
    return path


def checked(path: Path) -> tuple[bytes, dict]:
    """The key and the header of a file that decrypts end to end and whose migration this code can restore."""
    try:
        key = dump.load_key()
        header = dump.verify(path, key)
    except (OSError, BackupError) as e:
        raise BackupError(f"Not restoring {path.name}: {e}") from None
    versions = repo_migrations()
    oldest, newest = versions[0], versions[-1]
    version = str(header.get("migration", ""))
    if version > newest and not before_squash(version, oldest):
        raise BackupError(
            f"Not restoring: the backup is from migration {header['migration']}, newer than this "
            f"Clark's {newest}. Update Clark first."
        )
    if before_squash(version, oldest):
        raise BackupError(
            f"Not restoring: the backup is from migration {header['migration']}, older than this "
            f"Clark's first migration {oldest}. Restore it with the Clark release before the squash, "
            "then update Clark."
        )
    return key, header


def _apply_migrations() -> None:
    """The migrations newer than the restored database (`external/stack.py`). Hosted has no distro: setup
    applies them."""
    try:
        if not apply_migrations():
            log.warning("Hosted: run setup to apply migrations newer than this backup.")
    except Exception as e:
        raise NotMigrated(f"{STAYS_PAUSED} ({e})") from e


async def _replace(path: Path, key: bytes) -> None:
    await dump.restore_from(path, key)
    await asyncio.to_thread(_apply_migrations)


async def restore(db, path: Path) -> dict:
    """Verifies, pauses Clark, restores, migrates and resumes; the audit row says how it ended."""
    try:
        key, header = await asyncio.to_thread(checked, path)
    except BackupError as e:
        await audit(db, "backup.restore", path.name, {"result": "refused", "error": str(e)[:300]})
        raise
    interrupted = False
    # Ctrl+C is ignored while the restore runs: a second one would make asyncio.run raise KeyboardInterrupt and cancel
    # everything, and Clark would resume with pg_restore still going. It is a matter of seconds, and it is not skipped
    # for good: whatever still cancels this task (the first cancel) only waits for the restore to end.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        async with paused(db):
            work = asyncio.ensure_future(_replace(path, key))
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    interrupted = True  # cancelled again meanwhile: still wait, the restore must end first
            work.result()
    except Exception as e:
        if isinstance(e, StayPaused):
            await tell_owner(STAYS_PAUSED)
        await audit(db, "backup.restore", path.name, {"result": "failed", "error": str(e)[:300]})
        raise
    finally:
        signal.signal(signal.SIGINT, previous)
    await audit(
        db, "backup.restore", path.name, {"result": "ok", "migration": header["migration"], "interrupted": interrupted}
    )
    if interrupted:
        raise asyncio.CancelledError  # the restore had begun and was finished first; now the interrupt goes on
    return header
