from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from clark.kernel import google, voice_gate

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class FakeDb:
    def __init__(self, devices, busy_calendars=(), account="core@example.com", conversations=()):
        self.devices, self.conversations = devices, list(conversations)
        self.settings = {
            "notify.busy_calendars": list(busy_calendars),
            "google.pubsub": {"account": account},
            "notify.places": [],
            "notify.home": {"lat": 1, "lon": 2, "radius_m": 150},
            "notify.quiet_hours": None,
            "schedules.default_timezone": "Asia/Seoul",
        }

    async def select(self, table, **kw):
        return self.conversations if table == "conversations" else self.devices

    async def setting(self, key):
        return self.settings[key]


def device(**kw):
    return {
        "connected_at": NOW.isoformat(),
        "disconnected_at": None,
        "earphones": False,
        "at_home": False,
        "place": None,
        "id": "d1",
        "name": "phone",
        "capabilities": ["voice", "location"],
        **kw,
    }


class FakeApi:
    def __init__(self, items):
        self.items, self.calls, self.kwargs = items, [], []

    async def call(self, method, url, *, params=None, **kw):
        self.calls.append((method, url, params))
        self.kwargs.append(kw)
        return {"items": self.items}


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi([])
    monkeypatch.setattr(google, "api_for", lambda email: fake)
    return fake


async def test_gate_earphones(api):
    ok, why = await voice_gate.eligible(FakeDb([device(earphones=True)]), NOW)
    assert ok and "earphones: yes" in why
    assert api.calls == []  # nothing is read from the calendar unless the owner is at home
    assert not (await voice_gate.eligible(FakeDb([device()]), NOW))[0]


async def test_gate_home_and_busy(api):
    db = FakeDb([device(at_home=True)])
    assert (await voice_gate.eligible(db, NOW))[0]
    _, url, params = api.calls[0]
    assert url.endswith("/calendars/primary/events")  # empty busy_calendars: the pubsub account's primary
    assert params == {
        "timeMin": "2026-12-09T12:00:00+00:00",
        "timeMax": "2026-12-09T12:00:01+00:00",
        "singleEvents": "true",
        "maxResults": 1,
    }
    api.items = [{"start": {"date": "2026-12-09"}, "transparency": "transparent"}]  # all-day, free: still busy
    ok, why = await voice_gate.eligible(db, NOW)
    assert not ok and "busy" in why


async def test_gate_a_place_with_speak_counts_like_home(api):
    db = FakeDb([device(place="Office")])
    db.settings["notify.places"] = [{"name": "Office", "speak": False}, {"name": "Gym", "speak": True}]
    assert not (await voice_gate.eligible(db, NOW))[0] and api.calls == []
    db.settings["notify.places"][0]["speak"] = True
    ok, why = await voice_gate.eligible(db, NOW)
    assert ok and "at Office: yes" in why and "calendar free" in why
    api.items = [{"start": {"date": "2026-12-09"}}]
    assert not (await voice_gate.eligible(db, NOW))[0]  # busy, as at home


async def test_an_old_place_does_not_count(api):
    """Home was removed, or the phone may no longer read its location: no event takes back what it last said."""
    db = FakeDb([device(at_home=True)])
    db.settings["notify.home"] = None
    assert not (await voice_gate.eligible(db, NOW))[0]
    db = FakeDb([device(at_home=True, place="Gym", capabilities=["voice"])])
    db.settings["notify.places"] = [{"name": "Gym", "speak": True}]
    assert not (await voice_gate.eligible(db, NOW))[0]
    assert voice_gate.whereabouts(device(place=""), None) == (False, None)  # "" is "in none"


async def test_calendar_read_does_not_retry(api):
    """The voice gate and the Devices page wait on this read: a 429 or 5xx must fail at once (unreadable), not retry."""
    await voice_gate.eligible(FakeDb([device(at_home=True)]), NOW)
    assert api.kwargs[0].get("retry") is False


async def test_no_internet_is_an_unreadable_calendar(monkeypatch):
    """The Home page's status asks the gate too: it must not fail, and blame the database, for want of internet."""

    class Offline:
        async def call(self, *args, **kwargs):
            raise httpx.ConnectError("")

    monkeypatch.setattr(voice_gate.google, "api_for", lambda account: Offline())
    ok, why = await voice_gate.eligible(FakeDb([device(at_home=True)]), NOW)
    assert not ok and "calendar unreadable (ConnectError)" in why


async def test_disconnected_device_does_not_count(api):
    gone = device(earphones=True, at_home=True, disconnected_at=(NOW + timedelta(seconds=5)).isoformat())
    assert not (await voice_gate.eligible(FakeDb([gone]), NOW))[0]
    back = {**gone, "connected_at": (NOW + timedelta(seconds=9)).isoformat()}
    assert (await voice_gate.eligible(FakeDb([back]), NOW))[0]
    assert not voice_gate.connected(device(connected_at=None))


async def test_gate_condition_3_open_conversation(api):
    ok, why = await voice_gate.eligible(FakeDb([device()]), NOW)
    assert not ok and "owner spoke first: no" in why
    ok, why = await voice_gate.eligible(FakeDb([device()], conversations=[{"device_id": "d1"}]), NOW)
    assert ok and "owner spoke first: yes (phone)" in why


async def test_unread_reads_only_reports_and_unheard_spans():
    """Two queries: reports and critical rows, then unheard conversation spans; a heard span is never read (the
    table holds every span ever spoken). Merged oldest first."""

    def row(id, label, at, unheard=False):
        return {"id": id, "label": label, "unheard": unheard, "created_at": f"2026-12-10T00:00:0{at}+00:00"}

    rows = [
        row("r", "report", 3),
        row("e", "critical", 1),
        row("u", "conversation", 2, True),
        row("h", "conversation", 0),
    ]

    class Db:
        def __init__(self):
            self.queries = []

        async def select(self, table, *, in_=None, **eq):
            self.queries.append((in_, eq))
            assert eq.pop("is_null") == ("to_agent", "read_at") and eq.pop("from_agent") == "core"
            assert eq.pop("streaming") is False and eq.pop("order") == "created_at"
            labels = in_["label"] if in_ else [eq["label"]]
            return [r for r in rows if r["label"] in labels and all(r[k] == v for k, v in eq.items() if k != "label")]

    db = Db()
    unread = await voice_gate.unread(db, "core")
    assert [r["id"] for r in unread] == ["e", "u", "r"] and len(db.queries) == 2


def test_a_worn_watch_says_where_the_owner_is():
    phone = device(platform="android", at_home=True)
    watch = device(id="w", platform="wear", worn=True, at_home=False, place="")
    assert voice_gate.on_the_owner([phone, watch]) == [watch]
    for off in ({"worn": False}, {"capabilities": ["voice"]}, {"at_home": None, "place": None}):
        assert voice_gate.on_the_owner([phone, watch | off]) == [phone]  # its place is never the owner's


async def test_a_watch_charging_at_home_does_not_open_the_gate(api):
    phone = device(platform="android", place="")
    watch = device(id="w", platform="wear", worn=False, at_home=True)
    ok, _ = await voice_gate.eligible(FakeDb([phone, watch]), NOW)
    assert ok is False


async def test_a_phone_left_at_home_does_not_open_the_gate(api):  # a readable, free calendar
    phone = device(platform="android", at_home=True)
    watch = device(id="w", platform="wear", worn=True, at_home=False, place="")
    ok, _ = await voice_gate.eligible(FakeDb([phone, watch]), NOW)
    assert ok is False


async def test_without_a_home_an_old_at_home_places_nobody(api):
    phone = device(platform="android", earphones=True, at_home=True)
    watch = device(id="w", platform="wear", worn=True, at_home=False)
    db = FakeDb([phone, watch])
    assert (await voice_gate.eligible(db, NOW))[0] is False  # with a home: the phone was left there
    db.settings["notify.home"] = None
    assert (await voice_gate.eligible(db, NOW))[0] is True  # no event takes the old word back: it says nothing


async def test_earphones_on_a_phone_left_behind_do_not_open_the_gate():
    phone = device(platform="android", earphones=True, at_home=True)
    watch = device(id="w", platform="wear", worn=True, at_home=False, place="Office")
    ok, why = await voice_gate.eligible(FakeDb([phone, watch]), NOW)
    assert ok is False and "earphones: no" in why
    ok, _ = await voice_gate.eligible(FakeDb([phone | {"at_home": False, "place": "Office"}, watch]), NOW)
    assert ok is True


@pytest.mark.parametrize(
    ("hours", "at", "end"),
    [
        (("23:00", "07:00"), "2026-12-09T22:59", None),
        (("23:00", "07:00"), "2026-12-09T23:00", "2026-12-10T07:00"),
        (("23:00", "07:00"), "2026-12-10T06:59", "2026-12-10T07:00"),
        (("23:00", "07:00"), "2026-12-10T07:00", None),
        (("13:00", "14:30"), "2026-12-09T13:10", "2026-12-09T14:30"),
        (("13:00", "14:30"), "2026-12-09T12:59", None),
    ],
)
def test_quiet_hours_end_in_the_owners_zone(hours, at, end):
    seoul = ZoneInfo("Asia/Seoul")
    now = datetime.fromisoformat(at).replace(tzinfo=seoul).astimezone(UTC)
    got = voice_gate.quiet_end(dict(zip(("from", "to"), hours, strict=True)), seoul, now)
    assert (got and got.astimezone(seoul).strftime("%Y-%m-%dT%H:%M")) == end


async def test_in_quiet_hours_only_the_owners_own_conversation_is_open():
    """NOW is 21:00 in Seoul."""
    db = FakeDb([device(earphones=True)])
    db.settings["notify.quiet_hours"] = {"from": "20:00", "to": "07:00"}
    ok, why = await voice_gate.eligible(db, NOW)
    assert not ok and why.startswith("quiet hours")
    db.conversations = [{"device_id": "d1"}]
    assert (await voice_gate.eligible(db, NOW))[0]
