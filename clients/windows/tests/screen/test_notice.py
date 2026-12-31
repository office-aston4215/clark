import threading
from datetime import UTC, datetime, timedelta

import pytest

from clark.screen import notice


@pytest.fixture
def fake_windows(monkeypatch):
    live: set[int] = set()
    quit_ = threading.Event()
    counter = iter(range(1, 1000))
    made: list[tuple[int, int, int, int]] = []

    def create(rect):
        h = next(counter)
        live.add(h)
        made.append(rect)
        return h

    monitors = [((0, 0, 1920, 1080), 96), ((1920, 0, 4800, 1800), 216)]  # 100 % and 225 % scale
    monkeypatch.setattr(notice, "_monitors", lambda: monitors)
    monkeypatch.setattr(notice, "made", made, raising=False)
    monkeypatch.setattr(notice, "_create", create)
    monkeypatch.setattr(notice, "_destroy", live.discard)
    monkeypatch.setattr(notice, "_thread_id", lambda: 1)
    monkeypatch.setattr(notice, "_pump", lambda: quit_.wait(5))
    monkeypatch.setattr(notice, "_quit", lambda tid: quit_.set())
    return live, quit_


def test_border_hidden_on_every_exit(fake_windows):
    live, quit_ = fake_windows
    border = notice.Border()
    border.hide()  # never shown: nothing to do
    border.show()
    assert len(live) == 8  # four edges on each of two monitors
    border.show()  # already shown: no second set
    assert len(live) == 8
    border.hide()
    assert live == set()
    border.hide()  # idempotent

    quit_.clear()
    with pytest.raises(RuntimeError), notice.Border():
        assert len(live) == 8
        raise RuntimeError("the session failed")
    assert live == set()


def test_border_is_four_logical_pixels_on_every_edge_of_every_monitor(fake_windows):
    assert notice.BORDER_DIP == 4
    assert [notice.thickness(d) for d in (96, 120, 144, 216)] == [4, 5, 6, 9]
    assert notice.strips((0, 0, 1920, 1080), 4) == [
        (0, 0, 1920, 4),
        (0, 1076, 1920, 1080),
        (0, 0, 4, 1080),
        (1916, 0, 1920, 1080),
    ]
    with notice.Border():
        assert notice.made[:4] == notice.strips((0, 0, 1920, 1080), 4)
        assert notice.made[4:] == notice.strips((1920, 0, 4800, 1800), 9)  # the 225 % monitor: 9 physical px


def test_border_strips_are_red_and_left_out_of_capture(monkeypatch):
    calls = []
    monkeypatch.setattr(notice, "_register", lambda name, color: calls.append((name, color)) or name)
    monkeypatch.setattr(notice, "window", lambda cls, rect, uncaptured=False: calls.append((cls, rect, uncaptured)))
    notice._create((0, 0, 100, 4))
    assert calls == [("ClarkBorder", 0x0000FF), ("ClarkBorder", (0, 0, 100, 4), True)]  # COLORREF RGB(255, 0, 0)


def test_border_uses_the_work_area_above_the_taskbar():
    assert notice._work_area((0, 0, 1920, 1040), (0, 0, 1920, 1080)) == (0, 0, 1920, 1040)  # a 40 px taskbar


@pytest.mark.parametrize(
    "work", [(0, 0, 0, 0), (0, 0, 1920, 0), (100, 0, 50, 1040), (0, 0, 1920, 1200), (-5, 0, 1920, 1040)]
)
def test_border_rejects_an_empty_or_outside_work_area(monkeypatch, work):
    monkeypatch.setattr(notice, "_work_failed", False)
    assert notice._work_area(work, (0, 0, 1920, 1080)) == (0, 0, 1920, 1080)


def test_border_falls_back_to_the_monitor_rectangle_and_logs_once(monkeypatch, caplog):
    monkeypatch.setattr(notice, "_work_failed", False)
    assert notice._work_area(None, (0, 0, 1920, 1080)) == (0, 0, 1920, 1080)
    assert notice._work_area(None, (0, 0, 1920, 1080)) == (0, 0, 1920, 1080)
    assert len(caplog.records) == 1


def test_border_falls_back_to_96_dpi(monkeypatch):
    class Shcore:
        def __init__(self, fail):
            self.fail = fail

        def GetDpiForMonitor(self, monitor, kind, x, y):
            if self.fail == "raise":
                raise OSError("shcore missing")
            return -2147024809  # E_INVALIDARG

    for fail in ("raise", "hresult"):
        monkeypatch.setattr(notice, "_shcore", lambda f=fail: Shcore(f))
        assert notice.thickness(notice._dpi(123)) == 4  # strips still made, 4 physical px


async def test_notice_shows_the_toast_then_removes_it():
    class Toaster:
        def __init__(self):
            self.shown, self.removed = [], []

        def show_toast(self, toast):
            self.shown.append(toast.text_fields)

        def remove_toast(self, toast):
            self.removed.append(toast.tag)

    toaster = Toaster()
    await notice.notice(0.01, toaster=toaster, purpose="Read the mail")
    assert toaster.shown == [
        ["Clark will use this computer in 1 second", "Read the mail", "Press Copilot to take back control"]
    ] and toaster.removed == ["control"]


async def test_the_toast_covers_what_the_overlay_card_did_not(monkeypatch):
    """The overlay card counts only for the time the app confirmed it on screen; the toast shows the rest, and a
    toast that cannot be shown stops the control (it raises)."""

    class Cards:
        def __init__(self, left):
            self.left, self.asked = left, []

        async def notice(self, seconds, purpose):
            self.asked.append((seconds, purpose))
            return self.left

    class Toaster:
        def __init__(self, fail=False):
            self.shown, self.fail = 0, fail

        def show_toast(self, toast):
            if self.fail:
                raise OSError("no toasts")
            self.shown += 1

        def remove_toast(self, toast):
            pass

    for left, toasts in ((0.0, 0), (0.01, 1)):
        cards = Cards(left)
        monkeypatch.setattr(notice, "card", cards.notice)
        toaster = Toaster()
        await notice.notice(0.02, toaster=toaster)
        assert toaster.shown == toasts and cards.asked == [(0.02, None)]
    monkeypatch.setattr(notice, "card", Cards(0.02).notice)
    with pytest.raises(OSError):
        await notice.notice(0.02, toaster=Toaster(fail=True))


NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(notice, "_now", lambda: NOW)


def screen(monkeypatch, on=True, locked=False, input_at=NOW):
    monkeypatch.setattr(notice, "_screen_on", lambda: on)
    monkeypatch.setattr(notice, "session_locked", lambda: locked)
    owner = notice.OwnerInput()
    monkeypatch.setattr(owner, "last", lambda: input_at)
    return owner


@pytest.mark.parametrize(
    ("screen_on", "locked", "expected"),
    [(True, False, True), (False, False, False), (True, True, False), (None, False, True), (True, None, True)],
)
def test_in_use_is_screen_on_and_unlocked(monkeypatch, clock, screen_on, locked, expected):
    # unknown counts as in use: the owner gets the notice
    assert notice.in_use(screen(monkeypatch, screen_on, locked)) is expected


@pytest.mark.parametrize(
    ("idle", "expected"),
    [(0, True), (notice.IN_USE_INPUT_SECONDS, True), (notice.IN_USE_INPUT_SECONDS + 1, False), (3600, False)],
)
def test_in_use_needs_recent_input(monkeypatch, clock, idle, expected):
    assert notice.in_use(screen(monkeypatch, input_at=NOW - timedelta(seconds=idle))) is expected


def test_in_use_unknown_input_counts_recent(monkeypatch, clock):
    assert notice.in_use(screen(monkeypatch, input_at=None)) is True


def test_hooked_last_input_is_the_owners(monkeypatch, clock):
    monkeypatch.setattr(notice, "_system_input", lambda: pytest.fail("GetLastInputInfo read while hooked"))
    owner = notice.OwnerInput()
    owner.hooks_started()  # the start counts as input
    assert owner.last() == NOW
    owner.at = None
    owner.seen()
    assert owner.last() == NOW


def test_unhooked_last_input_is_getlastinputinfo(monkeypatch):
    monkeypatch.setattr(notice, "_system_input", lambda: NOW)
    owner = notice.OwnerInput()
    owner.hooks_started()
    owner.hooks_stopped()
    assert owner.last() == NOW


def test_idle_age_survives_the_tick_wrap():
    assert notice.idle_ms(now_tick=1_000, last_tick=400) == 600
    assert notice.idle_ms(now_tick=100, last_tick=0xFFFFFF00) == 100 + 0x100  # the 32-bit count wrapped between


def test_border_show_raises_when_a_strip_fails(fake_windows, monkeypatch):
    def fail(self, rect):
        raise OSError("no overlay")

    monkeypatch.setattr(notice.Border, "_make", fail)
    border = notice.Border()
    with pytest.raises(RuntimeError):
        border.show()
    assert not border.alive()


def test_border_show_raises_without_a_monitor(fake_windows, monkeypatch):
    monkeypatch.setattr(notice, "_monitors", list)
    with pytest.raises(RuntimeError):
        notice.Border().show()


def test_border_alive_while_shown(fake_windows):
    border = notice.Border()
    assert not border.alive()
    border.show()
    assert border.alive()
    border.hide()
    assert not border.alive()


def test_the_apps_own_watcher_answers_and_no_second_one_starts(monkeypatch):
    """The window class is registered once per process: a second watcher fails, the app's own included, so a screen
    query before the first report must not start one."""
    made: list = []

    class FakeWatcher:
        def __init__(self, on_change):
            self.on_change = on_change
            made.append(self)

        def start(self):
            pass

    monkeypatch.setattr(notice, "_screen", {})
    monkeypatch.setattr(notice, "_screen_reported", threading.Event())
    monkeypatch.setattr(notice, "_watcher", None)
    monkeypatch.setattr(notice, "SCREEN_WAIT_SECONDS", 0)
    monkeypatch.setattr(notice, "Watcher", FakeWatcher)
    got: list[dict] = []
    notice.start_watcher(got.append)
    assert notice._screen_on() is None  # nothing reported yet
    made[0].on_change({"locked": True})  # not about the screen
    assert not notice._screen_reported.is_set()
    made[0].on_change({"screen_on": False})
    assert notice._screen_on() is False
    assert got == [{"locked": True}, {"screen_on": False}]
    assert len(made) == 1
