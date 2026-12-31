"""The ops `ui-api` answers: what the owner does in the apps. An op named
in `OPS` takes its args model and the caller; every op is accepted from every signed-in device (D-FA). A module
of ops registers each with `@op(name, Args)`; `server` imports every such module."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from postgrest.exceptions import APIError
from postgrest.types import CountMethod
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from clark.external import tunnel
from clark.kernel.audit import audit as audit_write
from clark.kernel.db import Db
from clark.protocol import seal, ui

log = logging.getLogger("clark.ui_api")
PAGE = 50  # rows one page of a grows-only table reads when the app names no number
PAGE_MAX = 200  # and the most it may name


class OpError(Exception):
    """A refusal the owner should read: `code` is a `ui.ErrorCode`, `message` the text the app shows."""

    def __init__(self, code: ui.ErrorCode, message: str):
        super().__init__(message)
        self.code: ui.ErrorCode = code
        self.message = message


def not_found(thing: str, name: str) -> OpError:
    """The one not-found refusal: `<Thing> '<name>' does not exist.`"""
    return OpError("not_found", f"{thing} '{name}' does not exist.")


async def need_tunnel() -> None:
    """For what another device or a sign-in page comes back to at `api_host`."""
    if not await asyncio.to_thread(tunnel.is_set_up):
        raise OpError("refused", "Remote access is not set up on this PC. Restart Clark to try again.")


def sealed_to(key: str, text: str) -> str:
    """`text` sealed to an app's ephemeral X25519 public key, base64 (a sealed read, D-FA)."""
    try:
        return seal.seal(key, text)
    except ValueError:
        raise OpError("invalid", "Key is not an X25519 public key.") from None


# Exceptions whose text is a refusal in words for the owner: answered `refused` with it. A module
# of ops adds its own; a database rule's message (`APIError`) is one.
REFUSALS: list[type[Exception]] = []


async def audit(db: Db, caller: "Caller", action: str, target: str | None = None) -> None:
    """An audit row naming the device and the entry, never a value."""
    await audit_write(db, action, target, {"device": caller.device_id})


class Args(BaseModel):
    """An op's args: a field the op does not name is refused."""

    model_config = ConfigDict(extra="forbid")


NoArgs = Args


class Id(Args):
    id: str = Field(min_length=1)


class Name(Args):
    name: str


class Page(Args):
    """A page of a grows-only table, newest first: the rows older than `before`."""

    before: AwareDatetime | None = None
    limit: int = Field(PAGE, ge=1, le=PAGE_MAX)


@dataclass(frozen=True)
class Caller:
    """The device of the connection's hello: its id, and its platform (`None` when no device row has that id)."""

    device_id: str
    platform: str | None


@dataclass(frozen=True)
class Op:
    args: type[BaseModel]
    run: Callable[[Db, BaseModel, Caller], Awaitable[dict]]
    wakes: bool = True  # a success reads every open view again; False for an op that changes nothing


OPS: dict[str, Op] = {}


def op(name: str, args: type[BaseModel], *, wakes: bool = True):
    """Registers the decorated `async (db, args, caller) -> dict` as op `name`; `wakes=False` for a read."""

    def register(run):
        OPS[name] = Op(args, run, wakes)
        return run

    return register


# --- reads several pages share


async def newest(
    db: Db,
    table: str,
    at: str,
    limit: int,
    *,
    before: datetime | None = None,
    columns: str = "*",
    in_: dict[str, list] | None = None,
    **eq: Any,
) -> list[dict]:
    """The newest `limit` rows by column `at`, only those older than `before` when it is given. An `eq` value of None
    keeps the rows whose column is null."""
    q = db.client.table(table).select(columns)
    for column, value in eq.items():
        q = q.is_(column, "null") if value is None else q.eq(column, value)
    for column, values in (in_ or {}).items():
        q = q.in_(column, values)
    if before:
        q = q.lt(at, before.isoformat())
    return cast(list[dict], (await q.order(at, desc=True).limit(limit).execute()).data)


async def count(
    db: Db,
    table: str,
    *,
    column: str = "id",
    is_null: tuple[str, ...] = (),
    gt: dict | None = None,
    in_: dict[str, list] | None = None,
    **eq: Any,
) -> int:
    """How many rows match, counted by the database. `column`: one the table has, when it has no `id`."""
    q = db.client.table(table).select(column, count=CountMethod.exact, head=True)
    for key, value in eq.items():
        q = q.eq(key, value)
    for key in is_null:
        q = q.is_(key, None)
    for key, value in (gt or {}).items():
        q = q.gt(key, value)
    for key, values in (in_ or {}).items():
        q = q.in_(key, values)
    return (await q.execute()).count or 0


async def agent_slugs(db: Db) -> dict[str, str]:
    return {a["id"]: a["slug"] for a in await db.select("agents", columns="id,slug")}


_changing = asyncio.Lock()


async def change_setting(db: Db, key: str, change: Callable[[Any], Any]) -> None:
    """Stores what `change` makes of the setting's value now. One at a time, so that two changes at once both stay:
    this process alone writes settings while Clark runs."""
    async with _changing:
        db.invalidate_settings()  # the stored value, never one the cache still holds
        now = await db.setting(key)
        if (value := change(now)) != now:
            await db.update("settings", {"value": value}, key=key)


async def run(db: Db, call: ui.Call, caller: Caller) -> ui.Outcome:
    def refused(code: ui.ErrorCode, message: str) -> ui.Outcome:
        return ui.Outcome(request=call.request, ok=False, code=code, message=message)

    op = OPS.get(call.op)
    if op is None:
        return refused("invalid", f"Unknown op {call.op}.")
    try:
        args = op.args.model_validate(call.args)
    except ValidationError as e:
        first = e.errors()[0]
        return refused("invalid", f"{'.'.join(map(str, first['loc'])) or 'args'}: {first['msg']}.")
    try:
        data = await op.run(db, args, caller)
    except OpError as e:
        return refused(e.code, e.message)
    except APIError as e:
        return refused("refused", e.message or str(e))
    except tuple(REFUSALS) as e:
        return refused("refused", str(e))
    except Exception:  # its text may hold anything: logged here, never sent
        log.exception("op %s failed", call.op)
        return refused("failed", f"{call.op} failed.")
    return ui.Outcome(request=call.request, ok=True, data=data)
