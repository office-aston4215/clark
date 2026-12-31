from datetime import UTC, datetime, timedelta

from clark.voice.conversation import Conversations, report_device, talk_device

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def sec(n):
    return T0 + timedelta(seconds=n)


def test_closes_after_30s_silence():
    c = Conversations()
    c.open("d1", T0)
    assert c.current[1] == "d1"
    assert not c.due(sec(29))
    assert c.due(sec(30))
    c.close()
    assert c.current is None and not c.due(sec(99))


def test_silence_clock_stops_while_core_runs():
    c = Conversations()
    c.open("d1", T0)
    c.core_running(True, sec(10))
    assert not c.due(sec(500))
    c.core_running(False, sec(500))
    assert not c.due(sec(529))
    assert c.due(sec(530))
    c.owner_speaking(True, sec(510))
    c.owner_speaking(False, sec(520))
    assert not c.due(sec(549)) and c.due(sec(550))
    c.clark_speaking(True, sec(551))
    assert not c.due(sec(900))


def test_core_flag_survives_open():
    """Core's turn is Core's state: opening a conversation during it keeps the silence clock stopped."""
    c = Conversations()
    c.core_running(True, T0)
    c.open("d1", sec(1))
    assert not c.due(sec(100))
    c.core_running(False, sec(100))
    assert not c.due(sec(129)) and c.due(sec(130))


def dev(i, platform="windows", earphones=False, at=0, connected=True):
    return {
        "id": i,
        "platform": platform,
        "earphones": earphones,
        "state_at": sec(at).isoformat(),
        "connected_at": sec(1).isoformat() if connected else None,
        "disconnected_at": None,
        "screen_on": None,
        "locked": None,
        "last_input_at": None,
    }


def test_report_device_newest_earphones_first():
    ds = [dev("a", earphones=True), dev("b", earphones=True), dev("c"), dev("d", earphones=True, connected=False)]
    assert report_device(ds, {"a": sec(5), "b": sec(9), "c": sec(99), "d": sec(100)}) == "b"
    assert report_device([dev("p", "android"), dev("a", earphones=True)], {"p": sec(9)}) == "a"  # before the phone


def test_report_device_then_the_phone():
    ds = [dev("w"), dev("p", "android")]
    assert report_device(ds, {"w": sec(9), "p": sec(1)}) == "p"


def test_report_device_then_the_newest():
    ds = [dev("w1"), dev("w2"), dev("p", "android", connected=False)]
    assert report_device(ds, {"w1": sec(3), "w2": sec(7), "p": sec(99)}) == "w2"
    assert report_device([dev("p", "android", connected=False)], {}) is None


def test_repeated_quiet_call_does_not_extend_window():
    c = Conversations()
    c.open("d1", T0)
    c.owner_speaking(False, sec(20))
    assert c.due(sec(30))


def test_window_counts_from_busy_to_quiet_moment():
    c = Conversations()
    c.open("d1", T0)
    c.owner_speaking(True, sec(5))
    c.owner_speaking(False, sec(10))
    c.owner_speaking(False, sec(25))
    assert not c.due(sec(39))
    assert c.due(sec(40))


def test_report_device_missing_last_used_ranks_oldest():
    ds = [dev("a"), dev("b")]
    assert report_device(ds, {"b": sec(1)}) == "b"
    assert report_device(ds, {"a": None, "b": sec(1)}) == "b"


def test_call_never_closes_on_silence():
    c = Conversations()
    c.open("d1", T0, call=True, silence_seconds=20)
    assert c.due(sec(19)) is None
    assert all(c.due(sec(n)) != "close" for n in range(20, 600))
    assert c.current[1] == "d1"


def test_core_run_after_a_nudge_keeps_the_silence_length():
    """Core woken by a nudge runs and stays quiet: the next nudge says how long nobody has spoken (60 s), not 20 s."""
    c = Conversations()
    c.open("d1", T0, call=True, silence_seconds=20)
    assert c.due(sec(20)) == "nudge"
    c.core_running(True, sec(21))
    c.core_running(False, sec(40))
    assert c.due(sec(59)) is None and c.due(sec(60)) == "nudge"
    assert c.silent_since == T0


def test_call_nudges_once_per_quiet_period():
    c = Conversations()
    c.open("d1", T0, call=True, silence_seconds=20)
    assert c.due(sec(20)) == "nudge"
    assert c.due(sec(21)) is None and c.due(sec(39)) is None  # the clock restarted at the nudge
    assert c.due(sec(40)) == "nudge" and c.silent_since == T0  # silent for 40 s so far
    c.owner_speaking(True, sec(45))
    assert c.due(sec(90)) is None
    c.owner_speaking(False, sec(50))
    assert c.silent_since == sec(50)
    assert c.due(sec(69)) is None and c.due(sec(70)) == "nudge"
    c.clark_speaking(True, sec(75))
    c.clark_speaking(False, sec(80))
    assert c.due(sec(90)) is None and c.due(sec(100)) == "nudge"
    plain = Conversations()
    plain.open("d1", T0)
    assert plain.due(sec(30)) == "close" and plain.due(sec(31)) == "close"


def at(id, platform="android", place="", **kw):
    return dev(id, platform) | {"capabilities": ["location"], "at_home": False, "place": place} | kw


def test_report_device_leaves_out_what_is_elsewhere_than_the_worn_watch():
    watch = at("w", "wear", "office", worn=True)
    home, pc = at("p", at_home=True), dev("pc", "windows")
    last = {"p": sec(9), "w": sec(1)}
    assert report_device([home, watch], last) == "w"
    assert report_device([home | {"earphones": True}, watch], last) == "w"  # earphones left at home too
    assert report_device([home, watch, pc], last | {"pc": sec(5)}) == "pc"  # a device that knows no place stays
    assert report_device([at("p", place="office"), watch], last) == "p"  # together: the phone, as today
    assert report_device([at("p", place=None), watch | {"place": ""}], last) == "p"  # "" and none are one place
    for off in ({"worn": False}, {"disconnected_at": sec(2).isoformat()}):  # no watch to judge by: as today
        assert report_device([home, watch | off], last) == "p"
    assert report_device([home, watch], last, {"p"}) is None  # out of voice's reach, it still says where the owner is


def test_the_watch_talk_goes_to_the_earphones():
    w = dev("w", "wear")
    p, pc = dev("p", "android", earphones=True), dev("pc", earphones=True)
    busy = pc | {"screen_on": True, "locked": False, "last_input_at": sec(0).isoformat()}
    assert talk_device(w, [w, p, pc], {}, sec(1)) == "p"  # a headset on an empty desk is on nobody's ears
    assert talk_device(w, [w, p, pc], {"p": sec(1), "pc": sec(5)}, sec(1)) == "p"  # also when it was used last
    assert talk_device(w, [w, p, busy], {"p": sec(1), "pc": sec(5)}, sec(1)) == "pc"  # the most recently used
    assert talk_device(w | {"earphones": True}, [w, p], {}, sec(1)) == "w"
    assert talk_device(w, [w, p | {"earphones": False}], {}, sec(1)) == "w"
    assert talk_device(w, [w, dev("p", "android", earphones=True, connected=False)], {}, sec(1)) == "w"
    assert talk_device(w, [w, p], {}, sec(1), deaf={"p"}) == "w"
    assert talk_device(p, [w | {"earphones": True}, p], {}, sec(1)) == "p"  # only the watch's talks move


def test_the_watch_talk_never_goes_to_earphones_left_elsewhere():
    watch = at("w", "wear", "office", worn=True)
    home = at("p", at_home=True, earphones=True)
    assert talk_device(watch, [watch, home], {}, sec(1)) == "w"
    assert talk_device(watch, [watch, home | {"at_home": False, "place": "office"}], {}, sec(1)) == "p"
    assert talk_device(watch, [watch, dev("p", "android", earphones=True)], {}, sec(1)) == "p"  # it knows no place
