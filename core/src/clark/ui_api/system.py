"""Settings (D-FE, D-FP): the values no other op edits (each checked; a key another page edits names it,
D-EQ), the calendars to choose from, the audit log (paged) and backups (the view, now, drill, restore, import key;
export key as a sealed read). A restore runs as a process of its own (`clark.backup.restore`): its pause stops every
other Clark process, `ui-api` included."""

import asyncio
import subprocess
import sys
from typing import Annotated, Any, cast

import httpx
import keyring
from keyring.errors import KeyringError
from pydantic import AwareDatetime, Field, ValidationError

from clark.backup import dump, restore
from clark.backup.crypt import BackupError, key_from_text, key_to_text
from clark.common.config import BACKUP_KEY, KEYRING_SERVICE, Config
from clark.common.runtime import REPO_ROOT
from clark.kernel import google, voice_gate
from clark.kernel.db import Db
from clark.kernel.settings_spec import SPEC
from clark.ui_api import ops, views
from clark.ui_api.agents import SealedKey
from clark.ui_api.models import Sealed, opened

# Keys another section edits: its own checks (geofence room, provider lists, sign-ins) stay there.
OWNERS = {
    "compute": "Settings → Local models",
    "devices.auth": "the setup screens",
    "fcm": "Connections",
    "google.accounts": "Connections",
    "google.pubsub": "Connections",
    "notify.home": "Devices → Places",
    "notify.places": "Devices → Places",
    "voice.stt": "Settings → Voice",
    "voice.tts": "Settings → Voice",
}
STALL_MEASURED_SECONDS = 120  # measured: a shorter stall may restart healthy work
AUDIT_PAGE = 100
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


async def _settings(db: Db, args: dict) -> dict:
    """The values `settings.set` takes, by key, and whether a home is set (where Clark may speak up)."""
    values = {r["key"]: r["value"] for r in await db.select("settings")}
    return {"settings": {k: v for k, v in values.items() if k in SPEC}, "home": values.get("notify.home") is not None}


views.VIEWS["settings"] = views.ViewSpec(("settings",), _settings)


class SettingSet(ops.Args):
    key: str
    value: Any


@ops.op("settings.set", SettingSet)
async def settings_set(db: Db, args: SettingSet, caller: ops.Caller) -> dict:
    if args.key in OWNERS:
        raise ops.OpError("refused", f"{args.key} is edited on {OWNERS[args.key]}.")
    if args.key not in SPEC:
        raise ops.not_found("Setting", args.key)
    try:
        SPEC[args.key].validate_python(args.value, strict=True)
    except ValidationError as e:
        why = "; ".join(
            f"{'.'.join(map(str, err['loc']))}: {err['msg']}" if err["loc"] else err["msg"] for err in e.errors()
        )
        raise ops.OpError("invalid", f"{args.key} refused: {why}") from None
    await db.rpc("setting_set", p_key=args.key, p_value=args.value)
    low = args.key == "tasks.stall_seconds" and isinstance(args.value, int) and args.value < STALL_MEASURED_SECONDS
    return {
        "warning": f"Below {STALL_MEASURED_SECONDS} s a slow but healthy task may be taken for stalled and restarted."
        if low
        else None
    }


CALENDARS = "https://www.googleapis.com/calendar/v3/users/me/calendarList"


@ops.op("calendar.list", ops.NoArgs, wakes=False)
async def calendar_list(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    """Every connected account's calendars, `on` for those the voice gate reads now. A chosen one Google does not list
    stays in the answer by its id, so saving the choice does not drop it; `failed` names the accounts not
    read, `signed_out` those whose owner must sign in again."""
    chosen = {(c["account"], c["calendar"]) for c in await voice_gate.busy_calendars(db)}
    rows, failed, signed_out = [], [], []
    for account in await google.accounts(db):
        try:
            page = await google.api_for(account).call("GET", CALENDARS, params={"maxResults": 250}, retry=False)
        except (google.GoogleError, httpx.HTTPError):
            (signed_out if google.signed_out(account) else failed).append(account)
            continue
        for c in page.get("items", []):
            ids = {(account, c["id"])} | ({(account, "primary")} if c.get("primary") else set())
            rows.append(
                {
                    "account": account,
                    "calendar": c["id"],
                    "name": c.get("summaryOverride") or c.get("summary") or c["id"],
                    "on": bool(ids & chosen),
                }
            )
            chosen -= ids
    rows += [
        {"account": a, "calendar": c, "name": "Main calendar" if c == "primary" else c, "on": True}
        for a, c in sorted(chosen)
    ]
    return {"calendars": rows, "failed": failed, "signed_out": signed_out}


TEST_ALERT = "Test alert\nSent from Settings to check that critical alerts reach your devices. No action is needed."


@ops.op("alert.test", ops.NoArgs)
async def alert_test(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    """A critical report as Core writes one: it takes the real way to every device."""
    core = await db.core()
    await db.insert("messages", {"from_agent": core["id"], "to_agent": None, "label": "critical", "body": TEST_ALERT})
    await ops.audit(db, caller, "alert.test")
    return {}


class AuditPage(ops.Args):
    before: int | None = None  # the oldest id the app holds: the page before it
    since: AwareDatetime | None = None
    actor: str | None = None  # rows of actor `test` (the tests' own) only when asked by name
    action: tuple[
        Annotated[str, Field(pattern=r"^[a-z0-9_.]+$")], ...
    ] = ()  # prefixes, any of them; none: every action
    limit: int = Field(AUDIT_PAGE, ge=1, le=ops.PAGE_MAX)


@ops.op("audit.page", AuditPage, wakes=False)
async def audit_page(db: Db, args: AuditPage, caller: ops.Caller) -> dict:
    """Newest first, `limit` rows of what matches; `more` says whether older ones remain."""
    q = db.client.table("audit_log").select("id, at, actor, action, target, details")
    q = q.eq("actor", args.actor) if args.actor else q.neq("actor", "test")
    if args.action:
        q = q.like_any_of("action", ",".join(f"{a}%" for a in args.action))
    if args.since:
        q = q.gt("at", args.since.isoformat())
    if args.before is not None:
        q = q.lt("id", args.before)
    rows = cast(list[dict[str, Any]], (await q.order("id", desc=True).limit(args.limit + 1).execute()).data)
    ids = sorted(
        {
            d
            for r in rows
            if isinstance(r["details"], dict)
            for k in ("device", "device_id")
            if isinstance(d := r["details"].get(k), str)
        }
    )
    names = {d["id"]: d["name"] for d in await db.select("devices", in_={"id": ids})} if ids else {}
    return {"rows": rows[: args.limit], "more": len(rows) > args.limit, "devices": names}  # who did it, by name


def _backup_error(e: Exception) -> ops.OpError:
    return ops.OpError("failed" if isinstance(e, OSError) else "refused", str(e))


async def _backups(db: Db, args: dict) -> dict:
    """The files newest first, one whose check failed with the reason; the last restore as the audit log has it. Only
    its start: it still runs, or it ended without a word."""
    files = await asyncio.to_thread(restore.backups)
    runs = await db.select("audit_log", order="id", action="backup.run", in_={"target": [f["name"] for f in files]})
    failed = {
        r["target"]: r["details"].get("error") or "the check failed"
        for r in runs
        if r["details"].get("result") == "failed" and r["details"].get("stage") != "prune"
    }
    restores = await db.select("audit_log", order="id", in_={"action": ["backup.restore", "backup.restore.start"]})
    last = restores[-1] if restores else None
    keys = await db.select("audit_log", order="id", in_={"action": ["backup.export_key", "backup.import_key"]})
    return {
        "backups": [f | ({"failed_check": failed[f["name"]]} if f["name"] in failed else {}) for f in files],
        "last_restore": last
        and {
            "at": last["at"],
            "name": last["target"],
            "error": last["details"].get("error"),
            "result": last["details"].get("result", "started"),
        },
        "mode": Config.load().mode,
        # exported from the app, or typed into it: either way the owner has a copy
        "key_exported": bool(keys),
        "has_key": bool(await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, BACKUP_KEY)),
    }


# Neither the folder nor audit_log is in Realtime: read on the interval, and after each op (it wakes every open watch).
views.VIEWS["backup"] = views.ViewSpec(("settings",), _backups, every=60)


@ops.op("backup.now", ops.NoArgs)
async def backup_now(db: Db, args: ops.NoArgs, caller: ops.Caller) -> dict:
    try:
        return {"name": (await dump.run_backup(db)).name}
    except (BackupError, OSError) as e:
        raise _backup_error(e) from None


class Drill(ops.Args):
    name: str | None = None  # the newest when left out


@ops.op("backup.drill", Drill, wakes=False)
async def backup_drill(db: Db, args: Drill, caller: ops.Caller) -> dict:
    """Restores a backup into a scratch database (dropped again) and names the tables with fewer rows than the backup
    was made from; `counted` is false for a file that does not say how many there were."""
    try:
        listed = [b["name"] for b in restore.backups()]
        if not listed:
            raise BackupError("There are no backups yet.")
        path = restore.path_of(args.name or listed[0])
        rows = await dump.drill(path, dump.load_key())
    except (BackupError, OSError) as e:
        raise _backup_error(e) from None
    return {
        "name": path.name,
        "counted": all(made is not None for _, made, _ in rows),
        "differs": [t for t, made, restored in rows if made is not None and restored < made],
    }


def _spawn_restore(name: str) -> None:
    """`python -m clark.backup restore NAME`, out of the Supervisor's job (whose end would end it) and detached."""
    flags = CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [sys.executable, "-m", "clark.backup", "restore", name],
        cwd=REPO_ROOT,
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class Restore(ops.Name):
    backup_first: bool = False  # today's data goes into a backup of its own before it is replaced


@ops.op("backup.restore", Restore)
async def backup_restore(db: Db, args: Restore, caller: ops.Caller) -> dict:
    """Checked here first (the whole file decrypts, its migration fits); the restore then pauses Clark, this process
    included. The app reconnects and reads the outcome from the `backup.restore` audit row."""
    try:
        path = restore.path_of(args.name)
        await asyncio.to_thread(restore.checked, path)
        if args.backup_first:  # one that fails stops the restore: the owner was promised it
            await dump.run_backup(db, spare=path)
        await ops.audit(db, caller, "backup.restore.start", path.name)
        _spawn_restore(path.name)
    except BackupError as e:
        raise ops.OpError("refused", str(e)) from None
    except OSError as e:
        raise ops.OpError("failed", f"The restore did not start: {e}") from None
    return {}


class KeyArgs(ops.Args):
    key: Sealed = Field(description="the backup key's text, sealed")
    replace: bool = False  # another key is stored and goes: the owner was told what that means


@ops.op("backup.import_key", KeyArgs)
async def backup_import_key(db: Db, args: KeyArgs, caller: ops.Caller) -> dict:
    try:
        key = key_from_text(opened(args.key).strip())
    except BackupError as e:
        raise ops.OpError("invalid", str(e)) from None
    try:
        stored = keyring.get_password(KEYRING_SERVICE, BACKUP_KEY)
        if stored and stored.strip() != key_to_text(key) and not args.replace:
            raise ops.OpError(
                "refused",
                "Clark has another backup key. Replacing it makes the backups made with it "
                "impossible to restore without a copy of that key.",
            )
        keyring.set_password(KEYRING_SERVICE, BACKUP_KEY, key_to_text(key))
    except KeyringError as e:
        raise ops.OpError("failed", f"The keyring refused the key: {e}") from None
    await ops.audit(db, caller, "backup.import_key")
    return {}


class ExportKey(SealedKey):
    id: str | None = None  # the app sends "backup"; there is one backup key


@ops.op("backup.export_key", ExportKey, wakes=False)
async def backup_export_key(db: Db, args: ExportKey, caller: ops.Caller) -> dict:
    """A sealed read (D-FA): the key sealed to the asking app's key, audited without the value."""
    text = await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, BACKUP_KEY)
    if not text:
        raise ops.OpError("not_found", "There is no backup key. Run setup, or import one.")
    sealed = ops.sealed_to(args.key, text)
    await ops.audit(db, caller, "backup.export_key")
    return {"sealed": sealed}
