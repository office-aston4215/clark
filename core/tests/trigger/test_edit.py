"""Changing a trigger (store.edit) and the optional filters of a spec, without a database: what a change resets, what it
stops at Google, and which events a filter lets through."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.device_link import device_state
from clark.trigger import calendar, files, gmail, schedule, store

ME, WORK = "me@example.com", "work@example.com"
NOW = datetime(2026, 12, 29, 6, 0, tzinfo=UTC)


class FakeDb:
    """The rows an edit reads and writes; `update` matches as PostgREST does."""

    def __init__(self, *triggers: dict):
        self.agent = {"id": "a1", "slug": "mail", "permissions": {"google_accounts": [ME, WORK], "health": True}}
        self.triggers = list(triggers)
        self.settings = {
            "google.accounts": [ME, WORK],
            "schedules.default_timezone": "Asia/Seoul",
            "notify.places": [{"name": "Office"}],
        }

    async def setting(self, key):
        return self.settings[key]

    async def select(self, table, **eq):
        rows = {"agents": [self.agent], "triggers": self.triggers}.get(table, [])
        return [dict(r) for r in rows if all(r[k] == v for k, v in eq.items())]

    async def update(self, table, values, **eq):
        found = [r for r in self.triggers if all(r[k] == v for k, v in eq.items())]
        for r in found:
            r.update(values)
        return found

    async def rpc(self, name, **args):
        assert name == "trigger_cursor_store"
        return False  # the row has its new cursor by then


class Api:
    """What Google was asked, per account."""

    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def __call__(self, account):
        api = self

        class One:
            async def call(self, method, url, **kw):
                api.asked.append((account, url.rsplit("/v", 1)[1].split("/", 1)[1]))

        return One()


def trigger(kind: str, spec: dict, cursor: dict | None = None, **over) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "agent_id": "a1",
        "kind": kind,
        "spec": spec,
        "cursor": cursor or {},
        "enabled": True,
        "note": None,
        "note_by_owner": False,
        "problem": "old",
        "created_by": None,
    } | over


async def test_a_changed_schedule_starts_from_now_and_forgets_its_problem():
    row = trigger(
        "schedule", {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}, {"last_slot": "2026-01-01T00:00:00+00:00"}
    )
    db = FakeDb(row)
    await store.edit(db, row["id"], {"cron": "0 9 * * 1-5"}, note="  read the mail ")
    assert row["spec"] == {"cron": "0 9 * * 1-5", "timezone": "Asia/Seoul"}
    assert datetime.fromisoformat(row["cursor"]["last_slot"]) > datetime.now(UTC) - timedelta(minutes=1)
    assert (row["note"], row["note_by_owner"], row["problem"]) == ("read the mail", True, None)
    assert schedule.due(row["spec"], row["cursor"], datetime.now(UTC))[0] == []  # no slot of the past


async def test_the_same_spec_keeps_the_position_and_an_absent_note_stays():
    spec, cursor = {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}, {"last_slot": "2026-01-01T00:00:00+00:00"}
    row = trigger("schedule", spec, cursor, note="n")
    await store.edit(FakeDb(row), row["id"], dict(spec), keep_note=True)
    assert (row["cursor"], row["note"], row["note_by_owner"], row["problem"]) == (cursor, "n", False, "old")
    await store.edit(FakeDb(row), row["id"], dict(spec), note="")
    assert (row["cursor"], row["note"]) == (cursor, None)


async def test_a_one_time_schedule_that_ran_runs_again_only_at_a_time_to_come():
    row = trigger("schedule", {"at": "2026-01-01T09:00:00+09:00", "timezone": "Asia/Seoul"}, {"done": True})
    db = FakeDb(row)
    with pytest.raises(store.TriggerError, match="has passed"):
        await store.edit(db, row["id"], {"at": "2026-02-01T09:00"})
    await store.edit(db, row["id"], {"at": "2999-01-01T09:00"})
    assert "done" not in row["cursor"] and row["cursor"]
    assert schedule.next_slot(row["spec"], row["cursor"]) is not None


async def test_an_edit_is_checked_like_a_new_trigger_and_keeps_the_kind():
    row = trigger("webhook", {"auth": "hmac"})
    db = FakeDb(row)
    with pytest.raises(store.TriggerError, match="Unknown spec field"):
        await store.edit(db, row["id"], {"cron": "0 9 * * *"})
    await store.edit(db, row["id"], {"auth": "token"})
    assert (row["kind"], row["spec"], row["cursor"]) == ("webhook", {"auth": "token"}, {})
    with pytest.raises(store.TriggerError, match="No trigger"):
        await store.edit(db, str(uuid.uuid4()), {"auth": "token"})


async def test_a_gmail_trigger_moved_to_another_account_stops_the_old_watch():
    cursor = {"history_id": "5", "watch_renewed_at": "2026-12-28T00:00:00+00:00", "watch_labels": ["INBOX"]}
    row, api = trigger("gmail", {"account": ME, "label": "INBOX"}, cursor), Api()
    await store.edit(FakeDb(row), row["id"], {"account": WORK}, api)
    assert api.asked == [(ME, "users/me/stop")]
    assert set(row["cursor"]) == {"edited_at"}  # starts at the new account's present
    # another trigger still reads the account: its watch stays
    row, api = trigger("gmail", {"account": ME, "label": "INBOX"}, cursor), Api()
    await store.edit(FakeDb(row, trigger("gmail", {"account": ME, "label": "X"})), row["id"], {"account": WORK}, api)
    assert api.asked == []


async def test_a_gmail_trigger_keeps_its_place_for_a_sender_and_not_for_a_label():
    cursor = {"history_id": "5", "watch_renewed_at": "2026-12-28T00:00:00+00:00", "watch_labels": ["INBOX"]}
    row, api = trigger("gmail", {"account": ME, "label": "INBOX"}, dict(cursor)), Api()
    await store.edit(FakeDb(row), row["id"], {"account": ME, "from": ["Ann@Example.com", "ann@example.com"]}, api)
    assert row["spec"]["from"] == ["ann@example.com"] and row["cursor"] == cursor
    await store.edit(FakeDb(row), row["id"], {"account": ME, "label": "IMPORTANT"}, api)
    assert "history_id" not in row["cursor"] and row["cursor"]["watch_labels"] == ["INBOX"]
    assert api.asked == []


async def test_a_calendar_trigger_stops_its_channel_only_when_it_reads_another_calendar():
    cursor = {"channel_id": "c", "resource_id": "r", "sync_token": "s", "synced_at": "x", "upcoming": [1]}
    spec = {"account": ME, "calendar": "primary", "before_minutes": [10]}
    row, api = trigger("calendar", spec, dict(cursor)), Api()
    await store.edit(FakeDb(row), row["id"], spec | {"on": []}, api)
    assert row["cursor"] == cursor  # the same calendar, the same lead time
    await store.edit(FakeDb(row), row["id"], spec | {"before_minutes": [60]}, api)
    assert row["cursor"] == {"channel_id": "c", "resource_id": "r"} and api.asked == []
    await store.edit(FakeDb(row), row["id"], {"account": WORK}, api)
    assert api.asked == [(ME, "channels/stop")] and set(row["cursor"]) == {"edited_at"}


def test_what_a_file_or_monitor_change_keeps():
    watch = trigger("file_watch", {"folder": "D:/x", "glob": "*"}, {"seen": {"a": [1, 2]}, "gen": {"a": 3}})
    assert store.edited_cursor(watch, watch["spec"] | {"on": ["created"]}, NOW) == watch["cursor"]
    changed = store.edited_cursor(watch, watch["spec"] | {"glob": "*.pdf"}, NOW)
    assert "seen" not in changed and changed["gen"] == {"a": 3}  # or an old event's key would swallow a new one
    monitor = trigger(
        "monitor", {"server": "s", "tool": "t", "args": {}, "every": 60}, {"sha256": "h", "called_at": "x"}
    )
    assert store.edited_cursor(monitor, monitor["spec"] | {"every": 300}, NOW) == monitor["cursor"]
    assert "sha256" not in store.edited_cursor(monitor, monitor["spec"] | {"tool": "u"}, NOW)
    health = trigger("health", {"kind": "heart_rate", "above": 120})
    assert store.edited_cursor(health, {"kind": "heart_rate", "above": 90}, NOW) == {"enabled_at": NOW.isoformat()}


@pytest.mark.parametrize(
    ("kind", "spec", "message"),
    [
        ("gmail", {"account": ME, "from": []}, "non-empty"),
        ("gmail", {"account": ME, "from": ["Ann"]}, "not an email"),
        ("calendar", {"account": ME, "on": []}, "nothing ever fires"),
        ("calendar", {"account": ME, "on": ["moved"]}, "spec.on"),
        ("calendar", {"account": ME, "on": "created"}, "spec.on"),
        ("device", {"field": "place", "value": "Office", "on": "enter", "between": ["7:00", "10:00"]}, "spec.between"),
        ("device", {"field": "place", "value": "Office", "on": "enter", "between": ["07:00", "07:00"]}, "spec.between"),
        ("device", {"field": "place", "value": "Office", "on": "enter", "timezone": "Asia/Seoul"}, "goes with"),
        ("device", {"field": "locked", "between": ["07:00", "10:00"]}, "only for the place"),
    ],
)
async def test_a_wrong_filter_is_refused(kind, spec, message):
    db = FakeDb()
    with pytest.raises(store.TriggerError, match=message):
        await store.checked(db, db.agent, kind, spec)


async def test_every_change_named_is_no_filter():
    db = FakeDb()
    spec = await store.checked(db, db.agent, "calendar", {"account": ME, "on": ["cancelled", "changed", "created"]})
    assert "on" not in spec
    spec = await store.checked(db, db.agent, "calendar", {"account": ME, "on": ["cancelled", "created"]})
    assert spec["on"] == ["created", "cancelled"]


async def test_the_preview_is_the_servers_own_slots():
    db = FakeDb()
    assert await store.next_runs(db, {"at": "2020-01-01T09:00"}, 3) == {"next": [], "timezone": "Asia/Seoul"}
    got = await store.next_runs(db, {"cron": "0 9 * * *", "timezone": "Europe/Berlin"}, 3)
    assert len(got["next"]) == 3 and all("T09:00:00" in t for t in got["next"])
    # 02:30 does not exist on the spring-forward day: it runs just after the gap, as `due` runs it
    spec = {"cron": "30 2 * * *", "timezone": "Europe/Berlin"}
    first, second = schedule.upcoming(spec, datetime(2027, 3, 27, 12, tzinfo=UTC), 2)
    assert (first.hour, first.day, second.hour, second.minute) == (3, 28, 2, 30)
    with pytest.raises(store.TriggerError, match="only cron or at"):
        await store.next_runs(db, {"cron": "0 9 * * *", "tool": "x"}, 3)


def test_senders_are_matched_by_address_or_domain():
    def mail(sender: str) -> dict:
        return {"payload": {"headers": [{"name": "From", "value": sender}]}}

    assert gmail._wanted(mail("x"), None)
    assert gmail._wanted(mail("Ann <Ann@Example.com>"), ["ann@example.com"])
    assert gmail._wanted(mail('"boss@corp.com" <ann@example.com>'), ["@example.com"])
    assert not gmail._wanted(mail('"boss@corp.com" <ann@example.com>'), ["boss@corp.com"])  # a display name is anyone's
    assert not gmail._wanted(mail("ann@example.com.evil.net"), ["ann@example.com", "@example.com"])
    assert not gmail._wanted({}, ["ann@example.com"])


async def test_a_calendar_change_not_asked_for_fires_nothing(monkeypatch):
    sent = []

    async def emit(db, row, **event):
        sent.append(event["body"].splitlines()[0])

    monkeypatch.setattr(calendar.events, "emit", emit)
    row = trigger("calendar", {"account": ME, "calendar": "primary", "on": ["created", "cancelled"]})
    stamps = {"created": "2026-12-01T00:00:00.000Z", "updated": "2026-12-01T00:00:00.200Z"}
    for item in (stamps, stamps | {"updated": "2026-12-02T00:00:00Z"}, {"status": "cancelled"}):
        await calendar._emit(None, row, {"id": "e", **item})
    assert sent == ["Calendar: (no title) (created)", "Calendar: (no title) (cancelled)"]


def test_a_glob_of_several_patterns():
    assert files.matches("a/b.PNG", "*.jpg|*.png") and files.matches("b.jpg", "*.jpg | *.png")
    assert not files.matches("b.pdf", "*.jpg|*.png")


def test_a_place_trigger_fires_in_its_hours():
    day = {"between": ["07:00", "10:30"], "timezone": "Asia/Seoul"}
    night = {"between": ["22:00", "06:00"], "timezone": "Asia/Seoul"}

    def at(utc: str, spec: dict) -> bool:
        return device_state.in_hours(spec, f"2026-12-29T{utc}:00+00:00")

    assert device_state.in_hours({}, "2026-12-29T00:00:00+00:00")
    assert at("00:00", day) and at("22:00", day) and not at("01:30", day)  # 09:00, 07:00 and 10:30 in Seoul
    assert at("14:00", night) and at("20:59", night) and not at("21:00", night)  # 23:00, 05:59 and 06:00
