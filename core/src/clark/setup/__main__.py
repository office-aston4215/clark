"""`python -m clark.setup COMMAND`: setup of the Main Computer as the Clark app's setup screens drive it. The lines are
those of `clark.device.setup`, which holds what a device-only computer needs too (its sign-in, the scheduled task).

- `install`: `run.Install`; the database, keys, runtimes and models (`run.py`).
- `signin`: `SignIn`; this computer as a device, then the owner's user id in the database.
- `address`: `address.Address`; this computer's address, tunnel and push key; the last line has `host`, null when it
  had a tunnel already.
- `migrate`: an update's migrations and the models it pins anew, run by the installer while Clark is paused.
- `own-secret`, `own-secret-undo`, `db-roles`: `db_keys.py`; only the owner runs these."""

import asyncio
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

from postgrest.exceptions import APIError

from clark.common.config import Config, stored_public
from clark.common.runtime import REPO_ROOT
from clark.common.wsl import SetupError
from clark.device import setup as device
from clark.device.setup import SignIn, dispatch, emit


async def _store_owner(publishable_key: str | None, user_id: str) -> None:
    """The owner's user id (and the publishable key, once) in `devices.auth` (D-AY)."""
    from clark.kernel.db import Db

    db = await Db.connect(Config.load(), "owner")
    auth = await db.setting("devices.auth")
    value = {**auth, "owner_user_id": user_id} | ({"publishable_key": publishable_key} if publishable_key else {})
    await db.update("settings", {"value": value}, key="devices.auth")


async def _publishable_key() -> str | None:
    from clark.kernel.db import Db

    return (await (await Db.connect(Config.load(), "owner")).setting("devices.auth")).get("publishable_key") or None


def _install() -> dict:
    from clark.setup import run

    return run.run(run.Install.model_validate_json(sys.stdin.read()))


def _signin() -> None:
    args = SignIn.model_validate_json(sys.stdin.read())
    key = args.publishable_key or asyncio.run(_publishable_key())
    session = device.signin(args.model_copy(update={"publishable_key": key}))
    asyncio.run(_store_owner(key, session.user_id))


def _address() -> dict:
    from clark.setup import address

    return address.address(address.Address.model_validate_json(sys.stdin.read()))


async def _hosted_missing() -> list[str]:
    """This version's migrations the Hosted database does not have."""
    from clark.backup import restore
    from clark.kernel.db import Db

    db = await Db.connect(Config.load(), "owner")
    versions = restore.repo_migrations()
    try:
        applied = await db.rpc("applied_migrations")
    except APIError as e:
        if e.code != "PGRST202":  # PostgREST: no such function
            raise
        return versions  # a database without the function is older than all of them
    return [v for v in versions if v not in applied]


def _migrate() -> None:
    """Local: applied here, after a backup (`run.back_up_first`). Hosted: the owner applies them; this says which and
    how."""
    from clark.external import stack
    from clark.setup import run

    if stack.apply_migrations(run.back_up_first):
        return
    public = stored_public()
    if public.get("mode") != "hosted":
        emit(log="No database is set up on this computer: nothing to migrate here.")
        return
    if not (missing := asyncio.run(_hosted_missing())):
        emit(log="The Hosted database has every migration of this version.")
        return
    ref = (urlsplit(public["api_url"]).hostname or "").split(".")[0]
    link, push = (" ".join(step.argv) for step in stack.plan_setup("hosted", False, ref)[:2])
    raise SetupError(
        f"The Hosted database lacks: {', '.join(missing)}. Apply them in PowerShell, then press Run again: "
        f'cd "{REPO_ROOT}"; {" ".join(stack.SUPABASE_WIN)} login; {link}; {push}'
    )


def _update() -> None:
    from clark.setup import run

    _migrate()
    run.refresh_models()


def _db_keys(name: str) -> Callable[[], None]:
    def work() -> None:
        from clark.setup import db_keys

        getattr(db_keys, name)()

    return work


COMMANDS = {
    "install": _install,
    "signin": _signin,
    "address": _address,
    "migrate": _update,
    "own-secret": _db_keys("own_secret"),
    "own-secret-undo": _db_keys("own_secret_undo"),
    "db-roles": _db_keys("db_roles"),
}


def main(argv: list[str] | None = None) -> int:
    return dispatch(COMMANDS, argv, APIError)


if __name__ == "__main__":
    sys.exit(main())
