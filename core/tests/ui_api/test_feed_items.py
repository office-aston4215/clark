"""How a talk and a call read in the chat (board ChatVoiceWin), without the database."""

from clark.ui_api.feed import call_item, talk_item

NAMES = {"d1": "Galaxy S26 Ultra"}


def call(**over) -> dict:
    row = {
        "id": "c1",
        "created_at": "2026-12-20T12:40:00+09:00",
        "state": "ended",
        "result": None,
        "tries": 1,
        "ring_until": "2026-12-20T12:40:30+09:00",
        "next_at": None,
        "device_id": None,
        "answered_at": None,
        "ended_at": "2026-12-20T12:40:31+09:00",
        "reason": "2 reports",
    }
    return row | over


def test_a_closed_talk_names_its_device_and_turns():
    item = talk_item(
        {"id": "t1", "opened_at": "a", "closed_at": "b", "device_id": "d1", "close_reason": "owner"}, NAMES, 6
    )
    assert item == {
        "kind": "talk",
        "id": "talk:t1",
        "at": "a",
        "ended_at": "b",
        "device": "Galaxy S26 Ultra",
        "turns": 6,
        "failed": None,
    }
    broken = {"id": "t1", "opened_at": "a", "closed_at": "b", "device_id": "d1", "close_reason": "mic"}
    assert talk_item(broken, NAMES, 0)["failed"] == "mic"


def test_a_call_is_answered_declined_dropped_or_missed():
    answered = call_item(
        call(result="answered", device_id="d1", answered_at="2026-12-20T12:40:12+09:00"), NAMES, 30, True
    )
    assert (answered["outcome"], answered["device"], answered["rang_until"]) == (
        "answered",
        "Galaxy S26 Ultra",
        "2026-12-20T12:40:12+09:00",
    )
    assert call_item(call(result="declined"), NAMES, 30, False)["outcome"] == "declined"
    assert call_item(call(result="cancelled"), NAMES, 30, True)["outcome"] == "dropped"  # it had a conversation
    assert call_item(call(result="stopped"), NAMES, 30, True)["outcome"] == "answered"  # the emergency stop ended it
    assert call_item(call(result="stopped"), NAMES, 30, False)["outcome"] == "missed"
    missed = call_item(call(result="cancelled"), NAMES, 30, False)
    assert (missed["outcome"], missed["next_at"], missed["rang_until"]) == ("missed", None, "2026-12-20T12:40:30+09:00")


def test_the_ring_is_measured_from_its_own_start_to_its_end():
    """A redial starts long after the call's row; a cancelled ring ends before `ring_until`."""
    redial = call_item(
        call(ring_until="2026-12-20T12:50:30+09:00", ended_at="2026-12-20T12:50:12+09:00"), NAMES, 30, False
    )
    assert (redial["rang_from"], redial["rang_until"]) == ("2026-12-20T12:50:00+09:00", "2026-12-20T12:50:12+09:00")


def test_a_missed_call_that_rings_again_says_when():
    item = call_item(call(state="waiting", next_at="2026-12-20T12:45:00+09:00", ended_at=None), NAMES, 30, False)
    assert (item["outcome"], item["next_at"]) == ("missed", "2026-12-20T12:45:00+09:00")


def test_a_view_that_never_loaded_says_why_without_the_exception_text():
    import httpx

    from clark.ui_api.server import view_error

    assert view_error(httpx.ConnectError("secret host")) == "db_unavailable: Clark's database is not answering."
    assert view_error(KeyError("row")) == "view_failed: the page's data could not be read."
