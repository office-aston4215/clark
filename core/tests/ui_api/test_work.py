"""An Agent's tasks and their records against the real tables (marker db)."""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from clark.protocol import ui
from clark.ui_api import home, ops, server, views, work  # noqa: F401 - server registers every op and view

pytestmark = pytest.mark.db
CALLER = ops.Caller(str(uuid.uuid4()), "windows")


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


@pytest.fixture
async def pair(db):
    rows = [
        await db.insert("agents", {"slug": f"t-w{i}-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
        for i in range(2)
    ]
    yield rows
    for r in rows:
        await db.delete("message_content", to_agent=r["id"])  # no foreign key to agents: they would stay
        await db.delete("agents", id=r["id"])


async def test_routes_are_seen_from_both_ends(db, pair):
    a, b = pair
    await db.insert("agent_routes", {"from_agent": a["id"], "to_agent": b["id"]})
    listed = {x["slug"]: x["routes_to"] for x in (await views.VIEWS["agents"].read(db, {}))["agents"]}
    assert (listed[a["slug"]], listed[b["slug"]]) == ([b["slug"]], [])
    one = await views.VIEWS["agent"].read(db, {"slug": b["slug"]})
    assert (one["routes_to"], one["routes_from"]) == ([], [a["slug"]])


async def test_a_record_says_who_started_it_what_it_ran_and_what_it_handed_on(db, pair):
    a, b = pair
    task = await db.insert("tasks", {"agent_id": a["id"], "title": "Answer", "state": "waiting"})
    child = await db.insert(
        "tasks", {"agent_id": b["id"], "title": "Look", "body": "Look it up", "parent_id": task["id"]}
    )
    run = await db.insert(
        "sessions", {"agent_id": a["id"], "task_id": task["id"], "provider": "anthropic", "model": "m", "state": "open"}
    )
    await db.insert("tool_calls", {"session_id": run["id"], "tool": "t", "effect": False})
    await db.insert(
        "usage",
        {
            "agent_id": a["id"],
            "session_id": run["id"],
            "provider": "anthropic",
            "model": "m",
            "input": 2,
            "output": 3,
            "cache_read": 5,
        },
    )
    await db.insert(
        "approvals",
        {"agent_id": a["id"], "task_id": task["id"], "tool": "gmail_send", "args": {}, "summary": "Reply to Kim"},
    )
    record = (await call(db, "task.record", id=task["id"])).data
    assert [(p["tool"], p["summary"]) for p in record["approvals"]] == [("gmail_send", "Reply to Kim")]
    assert [(r["tokens"], r["tool_calls"]) for r in record["runs"]] == [(10, 1)]
    assert [(c["id"], c["agent"]) for c in record["children"]] == [(child["id"], b["slug"])]
    assert (record["task"]["asks"], record["task"]["line"], record["cause"]) == (
        True,
        "Reply to Kim waits for your approval",
        None,
    )
    assert record["task"]["stalled"] is False  # the app draws the record's task as a row of the list
    assert (await call(db, "task.record", id=child["id"])).data["cause"] == {
        "kind": "agent",
        "from": a["slug"],
        "text": "Look it up",
    }
    shown = await views.VIEWS["agent"].read(db, {"slug": a["slug"]})
    assert shown["agent"]["asks"] == 1 and [t["asks"] for t in shown["tasks"]] == [True]
    assert (await call(db, "task.record")).code == "invalid"
    assert (await call(db, "task.record", id=str(uuid.uuid4()))).code == "not_found"
    assert (await call(db, "task.record", session=str(uuid.uuid4()))).code == "not_found"


async def test_clarks_conversation_and_a_model_no_longer_offered(db, pair):
    a = pair[0]
    model = {"provider": "local", "model": "m"}
    await db.update("agents", {"model": model, "enabled": True}, id=a["id"])
    await db.update("agents", {"model_gone": "now"}, id=a["id"])  # alone: a change of the model clears it
    one = (await views.VIEWS["agent"].read(db, {"slug": a["slug"]}))["agent"]
    assert (one["state"], one["problems"], one["conversation"]) == ("no_model", ["m is no longer offered"], None)
    assert one["model_gone"]
    core = await db.core()
    talk = await db.insert(
        "sessions",
        {
            "agent_id": core["id"],
            "provider": "local",
            "model": "m",
            "state": "open",
            "started_at": "2100-01-01T00:00:00+00:00",
        },
    )
    try:
        assert (await views.VIEWS["agent"].read(db, {"slug": core["slug"]}))["agent"]["conversation"] == talk["id"]
    finally:
        await db.delete("sessions", id=talk["id"])


async def test_closed_tasks_come_a_page_at_a_time(db, pair):
    a = pair[0]
    for n in range(3):
        await db.insert(
            "tasks",
            {
                "agent_id": a["id"],
                "title": str(n),
                "state": "done",
                "result": {"result": f"r{n}\nmore"},
                "closed_at": f"2020-01-0{n + 1}T03:00:00+00:00",
            },
        )
    first = (await call(db, "tasks.page", agent=a["slug"], limit=2)).data
    assert [(t["title"], t["line"]) for t in first["tasks"]] == [("2", "r2"), ("1", "r1")]
    assert (first["done_today"], first["done_yesterday"]) == (0, 0)
    second = (await call(db, "tasks.page", agent=a["slug"], limit=2, before=first["tasks"][-1]["closed_at"])).data
    assert [t["title"] for t in second["tasks"]] == ["0"] and "today" not in second


async def test_tasks_closed_in_one_moment_stay_on_one_page(db, pair):
    """A cancelled tree closes at one time: `before` that time would skip the ones a page cut off."""
    a = pair[0]
    for n in range(3):
        await db.insert(
            "tasks",
            {
                "agent_id": a["id"],
                "title": str(n),
                "state": "failed",
                "result": {"error": "x"},
                "closed_at": "2020-01-01T03:00:00+00:00",
            },
        )
    first = (await call(db, "tasks.page", agent=a["slug"], limit=2)).data
    assert sorted(t["title"] for t in first["tasks"]) == ["0", "1", "2"]


async def test_approvals_by_outcome_and_the_owners_words(db, pair):
    a = pair[0]
    said = await db.insert("messages", {"to_agent": a["id"], "body": "Tell Kim yes"})
    root = await db.insert("tasks", {"agent_id": a["id"], "title": "Root", "origin_message_id": said["id"]})
    task = await db.insert("tasks", {"agent_id": a["id"], "title": "Answer", "parent_id": root["id"]})
    for state in ("pending", "executed", "failed", "denied"):
        await db.insert(
            "approvals",
            {"agent_id": a["id"], "task_id": task["id"], "tool": "t", "args": {}, "summary": state, "state": state},
        )

    async def page(state):
        return (await call(db, "approvals.page", agent=a["slug"], state=state)).data

    (waits,) = (await page("pending"))["approvals"]
    assert (waits["title"], waits["asked"]) == ("Answer", "Tell Kim yes")
    assert {r["summary"] for r in (await page("approved"))["approvals"]} == {"executed", "failed"}
    assert [r["summary"] for r in (await page("declined"))["approvals"]] == ["denied"]
    decided = await page("decided")
    assert (decided["total"], decided["decided"], decided["approved"], decided["declined"]) == (4, 3, 2, 1)
    assert len((await call(db, "approvals.page", agent=a["slug"])).data["approvals"]) == 4


async def test_usage_for_a_span_and_its_heaviest_tasks(db, pair):
    a = pair[0]
    tasks = [await db.insert("tasks", {"agent_id": a["id"], "title": t}) for t in ("small", "big")]
    used = {"agent_id": a["id"], "provider": "anthropic", "model": "m", "output": 0}
    await db.insert("usage", used | {"task_id": tasks[0]["id"], "input": 1})
    ten_days = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    await db.insert("usage", used | {"task_id": tasks[1]["id"], "input": 9, "at": ten_days})
    month = (await call(db, "usage.page", agent=a["slug"])).data
    assert [(t["title"], t["tokens"]) for t in month["heaviest"]] == [("big", 9), ("small", 1)] and len(
        month["days"]
    ) == 30
    week = (await call(db, "usage.page", agent=a["slug"], span=7)).data
    assert [t["title"] for t in week["heaviest"]] == ["small"] and len(week["days"]) == 7
    assert (await call(db, "usage.page", agent=a["slug"], span=8)).code == "invalid"


async def test_a_trigger_says_its_week_its_last_and_its_next_time(db, pair):
    a = pair[0]
    spec = {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}
    daily = await db.insert("triggers", {"agent_id": a["id"], "kind": "schedule", "spec": spec})
    quiet = await db.insert("triggers", {"agent_id": a["id"], "kind": "manual", "spec": {}})
    old = await db.insert("triggers", {"agent_id": a["id"], "kind": "manual", "spec": {}})
    for trigger, days in ((daily, 0), (daily, 0), (daily, 9), (old, 20), (old, 12), (quiet, 40)):
        at = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        await db.insert(
            "events",
            {
                "agent_id": a["id"],
                "trigger_id": trigger["id"],
                "source": "schedule",
                "body": "b",
                "dedup_key": uuid.uuid4().hex,
                "created_at": at,
            },
        )
    shown = {t["id"]: t for t in (await views.VIEWS["agent"].read(db, {"slug": a["slug"]}))["triggers"]}
    assert shown[daily["id"]]["week"] == [0, 0, 0, 0, 0, 0, 2] and shown[daily["id"]]["last"]
    assert datetime.fromisoformat(shown[daily["id"]]["next"]).hour == 9
    # 40 days: past the kept 30
    assert [shown[quiet["id"]][k] for k in ("week", "last", "next")] == [
        [0] * 7,
        None,
        None,
    ]
    # the newest of two
    assert datetime.now(UTC) - datetime.fromisoformat(shown[old["id"]]["last"]) < timedelta(days=13)


async def test_done_today_and_yesterday_turn_at_the_owners_midnight(db, pair, monkeypatch):
    a = pair[0]
    zone = ZoneInfo("Pacific/Marquesas")  # -09:30: no PC this runs on

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2020, 6, 15, 0, 0, 30, tzinfo=zone).astimezone(tz)

    async def owner_zone(db):
        return zone

    monkeypatch.setattr(work, "datetime", Clock)
    monkeypatch.setattr(home, "owner_zone", owner_zone)
    midnight = datetime(2020, 6, 15, tzinfo=zone)
    second = timedelta(seconds=1)
    day = timedelta(days=1)
    for title, at in (
        ("today", midnight + second),
        ("late", midnight - second),
        ("early", midnight - day + second),
        ("before", midnight - day - second),
    ):
        await db.insert(
            "tasks",
            {
                "agent_id": a["id"],
                "title": title,
                "state": "done",
                "result": {"result": "r"},
                "closed_at": at.isoformat(),
            },
        )
    page = (await call(db, "tasks.page", agent=a["slug"])).data
    assert [(t["title"], t["day"]) for t in page["tasks"]] == [
        ("today", "2020-06-15"),
        ("late", "2020-06-14"),
        ("early", "2020-06-14"),
        ("before", "2020-06-13"),
    ]
    assert (page["today"], page["done_today"], page["yesterday"], page["done_yesterday"]) == (
        "2020-06-15",
        1,
        "2020-06-14",
        2,
    )


async def test_a_route_to_an_agent_added_between_the_reads_is_left_out(db, pair, monkeypatch):
    a = pair[0]
    select = db.select

    async def late(table, **kw):
        rows = await select(table, **kw)
        return [*rows, {"from_agent": a["id"], "to_agent": str(uuid.uuid4())}] if table == "agent_routes" else rows

    monkeypatch.setattr(db, "select", late)
    listed = {x["slug"]: x["routes_to"] for x in (await views.VIEWS["agents"].read(db, {}))["agents"]}
    assert listed[a["slug"]] == []


async def test_usage_rows_reads_only_the_days_asked_for(db, pair):
    a = pair[0]
    used = {"agent_id": a["id"], "provider": "anthropic", "model": "m", "input": 1, "output": 0}
    await db.insert("usage", used)
    await db.insert("usage", used | {"at": (datetime.now(UTC) - timedelta(days=10)).isoformat()})
    assert [len(await home.usage_rows(db, n, agent_id=a["id"])) for n in (7, 30)] == [1, 2]
