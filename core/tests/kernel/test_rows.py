"""The row types against the database, read from PostgREST's own description of it."""

from typing import get_type_hints

import httpx
import pytest

from clark.common.config import Config
from clark.kernel.rows import CallRow, DeviceRow, MessageRow, TaskRow

JSON_TYPES = {"integer": int, "boolean": bool, "string": str, "array": list[str]}


@pytest.mark.db
async def test_row_types_match_the_schema(db):
    cfg = Config.load_test()
    async with httpx.AsyncClient() as http:
        answer = await http.get(
            f"{cfg.api_url}/rest/v1/", headers={"apikey": cfg.service_key, "Authorization": f"Bearer {cfg.service_key}"}
        )
    found = answer.raise_for_status().json()["definitions"]
    for table, row in {"tasks": TaskRow, "messages": MessageRow, "devices": DeviceRow, "calls": CallRow}.items():
        columns, typed = found[table]["properties"], get_type_hints(row)
        assert set(typed) == set(columns), table
        for name, column in columns.items():
            if "type" not in column:
                continue  # jsonb: any JSON value
            want = JSON_TYPES[column["type"]]
            if table == "messages":  # a view: PostgREST does not know which of its columns are never null
                assert typed[name] in (want, want | None), f"{table}.{name}"
            else:
                nullable = name not in found[table]["required"]
                assert typed[name] == (want | None if nullable else want), f"{table}.{name}"
