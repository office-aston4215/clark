"""Thin async access to Clark's tables through supabase-py, with the service key or, when the supervisor gave this
process one, a key of its own role."""

import copy
import os
import time
from collections.abc import AsyncIterator
from typing import Any, Literal, cast, overload

import jwt
from supabase import AsyncClient, AsyncClientOptions, acreate_client

from clark.common.config import Config
from clark.kernel.one_write import one_write_client
from clark.kernel.rows import CallRow, DeviceRow, MessageRow, TaskRow

PAGE_ROWS = 1000  # = max_rows in supabase/config.toml (Hosted's default is the same): a shorter page is the last
# Primary keys other than `id`: every select ends its order with the primary key, so no row is read twice or skipped.
PRIMARY_KEYS = {
    "agent_routes": ("from_agent", "to_agent"),
    "credentials": ("name",),
    "device_queues": ("device_id",),
    "heartbeats": ("kind", "id"),
    "ingest_files": ("source_id", "key"),
    "memory_entities": ("memory_id", "entity_id"),
    "key_budgets": ("key_id", "span"),
    "key_windows": ("key_id", "span"),
    "model_prices": ("provider",),
    "memory_processing": ("item_id", "stage"),
    "message_delivery": ("message_id",),
    "message_spans": ("message_id", "seq"),
    "model_limits": ("provider", "model", "credential"),
    "model_lists": ("provider",),
    "phone_notifications": ("device_id", "key"),
    "segment_members": ("session_id", "seq", "item_id"),
    "session_segments": ("session_id", "seq"),
    "settings": ("key",),
}

JWT_SECRET = "db.jwt_secret"  # keyring: what signs this computer's database keys, once setup made one (`own-secret`)
# keyring: a JSON list of process names (`agent:*` for every Agent) that get a key of their own role instead of the
# service key; none by default. Setup's `db-roles` writes it.
ROLES_ON = "db.roles"
DB_ROLES = {  # by process name (`supervisor.processes`); every other Agent's is clark_agent
    "mcp-host": "clark_mcp_host",
    "browser": "clark_screen",
    "computer-use": "clark_screen",
    "agent:core": "clark_core",
}
TOKEN_ENV = "CLARK_DB_TOKEN"
# This process's own key. Taken out of the environment here, before anything can start a child that would inherit it.
_token = os.environ.pop(TOKEN_ENV, None)


def db_role(process: str) -> str | None:
    """The database role made for a process; None: it has only the service key."""
    return DB_ROLES.get(process) or ("clark_agent" if process.startswith("agent:") else None)


def role_token(role: str, secret: str) -> str:
    """A key that the Local stack signed with `secret` accepts as `role`. It lasts as long as the CLI's service key: a
    `Db` cannot take a new one, and a changed secret ends it."""
    return jwt.encode({"iss": "clark", "role": role, "exp": int(time.time()) + 10 * 365 * 86400}, secret, "HS256")


def signed_with(key: str, secret: str) -> bool:
    try:
        jwt.decode(key, secret, ["HS256"])
    except jwt.PyJWTError:  # an empty secret too
        return False
    return True


def storable(value: Any) -> Any:
    """`value` as Postgres can store it: every text in it, keys too, without NUL and with `?` for a lone surrogate. Such
    text comes from outside (a mail, a file, a tool's output) and is not ours to refuse."""
    if isinstance(value, str):
        if value.isascii() and "\x00" not in value:
            return value
        return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {storable(k): storable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [storable(v) for v in value]
    return value


class Db:
    """Every write through it is made `storable` here, so no caller has to."""

    def __init__(self, client: AsyncClient):
        self.client = client
        self._settings: dict[str, tuple[float, Any]] = {}

    def invalidate_settings(self) -> None:
        self._settings.clear()

    @overload
    async def one(self, table: Literal["tasks"], *, columns: str = "*", **eq: Any) -> TaskRow | None: ...
    @overload
    async def one(self, table: Literal["messages"], *, columns: str = "*", **eq: Any) -> MessageRow | None: ...
    @overload
    async def one(self, table: Literal["devices"], *, columns: str = "*", **eq: Any) -> DeviceRow | None: ...
    @overload
    async def one(self, table: Literal["calls"], *, columns: str = "*", **eq: Any) -> CallRow | None: ...
    @overload
    async def one(self, table: str, *, columns: str = "*", **eq: Any) -> dict | None: ...
    async def one(self, table: str, *, columns: str = "*", **eq: Any) -> Any:
        """Zero or one matching row; refuse an ambiguous result instead of silently picking a row."""
        q = self.client.table(table).select(columns)
        for key, value in eq.items():
            q = q.eq(key, value)
        rows = cast(list[dict], (await q.limit(2).execute()).data)
        if len(rows) > 1:
            raise ValueError(f"expected at most one {table} row")
        return rows[0] if rows else None

    async def scan(self, table: str, *, key: str = "id", columns: str = "*", **eq: Any) -> AsyncIterator[dict]:
        """Stream rows in a unique, immutable key order. Concurrent deletions cannot shift later pages.

        This is a live scan, not a transaction snapshot; inserts behind the cursor belong to the next scan.
        The selected columns must include the cursor key.
        """
        cursor = None
        while True:
            q = self.client.table(table).select(columns).order(key)
            for column, value in eq.items():
                q = q.eq(column, value)
            if cursor is not None:
                q = q.gt(key, cursor)
            page = cast(list[dict], (await q.limit(PAGE_ROWS).execute()).data)
            for row in page:
                yield row
            if len(page) < PAGE_ROWS:
                return
            next_cursor = page[-1][key]
            if next_cursor == cursor:
                raise ValueError("scan requires a unique cursor key")
            cursor = next_cursor

    @classmethod
    async def connect(cls, cfg: Config, actor: str = "system") -> "Db":
        """`actor` goes out as `x-clark-actor` on every request: `audit_write` reads it as the default actor."""
        local = cfg.api_url.startswith("http://")  # through wslrelay.exe; Hosted is HTTP/2 over TLS
        key = _token if _token and cfg.mode == "local" else cfg.service_key
        options = AsyncClientOptions(
            headers={"x-clark-actor": actor}, httpx_client=one_write_client() if local else None
        )
        return cls(await acreate_client(cfg.api_url, key, options))

    @overload
    async def select(
        self,
        table: Literal["tasks"],
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> list[TaskRow]: ...
    @overload
    async def select(
        self,
        table: Literal["messages"],
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> list[MessageRow]: ...
    @overload
    async def select(
        self,
        table: Literal["devices"],
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> list[DeviceRow]: ...
    @overload
    async def select(
        self,
        table: Literal["calls"],
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> list[CallRow]: ...
    @overload
    async def select(
        self,
        table: str,
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> list[dict]: ...
    async def select(
        self,
        table: str,
        *,
        order: str | None = None,
        is_null: tuple[str, ...] = (),
        not_null: tuple[str, ...] = (),
        gt: dict[str, Any] | None = None,
        in_: dict[str, list] | None = None,
        columns: str = "*",
        **eq: Any,
    ) -> Any:
        """All matching rows, paged past the server's max_rows: by `order`, equal values and no `order` by the primary
        key. `in_` keeps rows whose column is one of the values; an empty list matches nothing (no request). `columns`
        is PostgREST's select list."""
        if in_ and not all(in_.values()):
            return []
        rows: list[dict] = []
        key = PRIMARY_KEYS.get(table, ("id",))
        by = [order, *(c for c in key if c != order)] if order else key
        while True:
            q = self.client.table(table).select(columns)
            for column, value in eq.items():
                q = q.eq(column, value)
            for column in is_null:
                q = q.is_(column, None)
            for column in not_null:
                q = q.not_.is_(column, None)
            for column, value in (gt or {}).items():
                q = q.gt(column, value)
            for column, values in (in_ or {}).items():
                q = q.in_(column, values)
            for column in by:
                q = q.order(column)
            page = cast(list[dict], (await q.range(len(rows), len(rows) + PAGE_ROWS - 1).execute()).data)
            rows += page
            if len(page) < PAGE_ROWS:
                return rows

    async def core(self) -> dict:
        """Core's agent row (the one human_channel Agent); ValueError when there is none."""
        core = await self.one("agents", human_channel=True)
        if core is None:
            raise ValueError("Core agent is missing")
        return core

    async def superior(self, agent_id: str) -> str:
        """The id of the Agent that hears this one's errors and notices: its nearest superior that is on, else Core."""
        return await self.rpc("agent_superior", p_agent=agent_id)

    async def setting(self, key: str):
        if (cached := self._settings.get(key)) and time.monotonic() - cached[0] < 5:
            return copy.deepcopy(cached[1])
        row = await self.one("settings", key=key)
        if row is None:
            raise ValueError(f"missing setting {key}")
        self._settings[key] = (time.monotonic(), copy.deepcopy(row["value"]))
        return row["value"]

    async def insert(self, table: str, row: dict) -> dict:
        return cast(dict, (await self.client.table(table).insert(storable(row)).execute()).data[0])

    async def upsert(self, table: str, row: dict | list[dict], on_conflict: str = "") -> dict:
        """`on_conflict`: the unique columns, comma-separated, when they are not the primary key. Several rows go in
        one request; the first stored row comes back."""
        if table == "settings":
            self.invalidate_settings()
        return cast(
            dict, (await self.client.table(table).upsert(storable(row), on_conflict=on_conflict).execute()).data[0]
        )

    async def insert_new(self, table: str, row: dict, key: str) -> dict | None:
        """Insert unless a row with the same `key` column value exists. Returns the new row, or None for a duplicate
        (PostgREST's ignore-duplicates returns no row then)."""
        q = self.client.table(table).upsert(storable(row), on_conflict=key, ignore_duplicates=True)
        data = cast(list[dict], (await q.execute()).data)
        return data[0] if data else None

    async def update(self, table: str, values: dict, *, is_null: tuple[str, ...] = (), **eq: Any) -> list[dict]:
        if table == "settings":
            self.invalidate_settings()
        return cast(
            list[dict], (await _filtered(self.client.table(table).update(storable(values)), eq, is_null).execute()).data
        )

    async def delete(self, table: str, **eq: Any) -> list[dict]:
        if table == "settings":
            self.invalidate_settings()
        return cast(list[dict], (await _filtered(self.client.table(table).delete(), eq).execute()).data)

    async def rpc(self, name: str, **args: Any) -> Any:
        """One call. A set-returning function's rows are cut at max_rows here: use `rpc_rows` for those."""
        if name == "setting_set":  # the one function that writes settings: this process reads its own write
            self.invalidate_settings()
        return (await self.client.rpc(name, storable(args)).execute()).data

    async def rpc_rows(self, name: str, **args: Any) -> list:
        """Every row of a set-returning function, paged past the server's max_rows: PostgREST applies offset and
        limit to the function's result in the order the function returns it, so the function's own ORDER BY must be
        total. Each page calls the function again."""
        rows: list = []
        args = storable(args)
        while True:
            page = cast(
                list, (await self.client.rpc(name, args).range(len(rows), len(rows) + PAGE_ROWS - 1).execute()).data
            )
            rows += page
            if len(page) < PAGE_ROWS:
                return rows


def _filtered(q, eq: dict, is_null: tuple[str, ...] = ()):
    if not eq and not is_null:  # an unfiltered update or delete would hit every row
        raise ValueError("update and delete need at least one column filter")
    for column, value in eq.items():
        q = q.eq(column, value)
    for column in is_null:
        q = q.is_(column, None)
    return q
