import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from windows_toasts import (
    AudioSource,
    ToastActivatedEventArgs,
    ToastDismissalReason,
    ToastDismissedEventArgs,
    ToastScenario,
)

from clark.device import toast
from clark.device.toast import (
    CLEAR_STOP,
    ICON,
    STOP_LINES,
    ToastAction,
    Toasts,
    toasts_for,
)
from clark.protocol.contracts import (
    About,
    ApprovalItem,
    Call,
    CallAnswer,
    CallDecline,
    CallHangup,
    Critical,
    EmergencyStop,
    NotifyState,
    ReadCritical,
    Reports,
    TalkWanted,
)

AT, LATER = "2026-12-09T08:30:00+00:00", "2026-12-09T09:00:00+00:00"
CRITICAL = Critical(id=uuid.uuid4(), body="The front door is open", created_at=AT)


def state(reports=0, through=AT, critical=(), core=False, high=0, stop=False, approvals=(), call=None) -> NotifyState:
    return NotifyState(
        version=1,
        reports=Reports(count=reports, high=high, through=through if reports else None),
        critical=list(critical),
        stop=stop,
        approvals=list(approvals),
        core_down=core,
        home=None,
        call=call,
    )


def seen(action: ToastAction):
    """An action as its parts, its click numbered 7 (a click is a function of the queue number)."""
    return action.tag, action.lines, action.alarm, action.place if action.click is None else action.click(7)


def test_toast_plan():
    shown: dict[str, ToastAction] = {}

    def step(s):
        actions = toasts_for(s, shown)
        for a in actions:
            if a.lines:
                shown[a.tag] = a
            else:
                del shown[a.tag]
        return [seen(a) for a in actions]

    assert step(state(reports=1)) == [("reports", ("New reports: 1",), False, "chat")]
    assert step(state(reports=1)) == []  # the same state again (a reconnect): nothing redrawn
    # a new count replaces the toast with the same tag
    assert step(state(reports=2, through=LATER)) == [("reports", ("New reports: 2",), False, "chat")]
    assert step(state()) == [("reports", (), False, None)]  # count 0: removed
    (alarm,) = step(state(critical=[CRITICAL]))
    assert alarm == (str(CRITICAL.id), (CRITICAL.body,), True, ReadCritical(id=CRITICAL.id, seq=7))
    assert step(state()) == [(str(CRITICAL.id), (), False, None)]  # read on some device: removed here too
    assert step(state(core=True)) == [("core", ("Clark Core is not responding",), False, "")]
    assert shown.keys() == {"core"}


class FakeToaster:
    def __init__(self):
        self.shown, self.removed = [], []

    def clear_toasts(self):
        pass

    def show_toast(self, toast):
        self.shown.append(toast)

    def remove_toast(self, toast):
        self.removed.append(toast.tag)


def test_swiped_alarm_is_drawn_again_until_read():
    """A critical report repeats until the owner reads it."""
    toaster, clicks = FakeToaster(), []
    toasts = Toasts(on_click=clicks.append, post=lambda f, *args: f(*args), toaster=toaster)
    toasts.apply(state(critical=[CRITICAL]))
    (alarm,) = toaster.shown
    alarm.on_dismissed(ToastDismissedEventArgs(ToastDismissalReason.UserCanceled))  # swiped away, still unread
    assert len(toaster.shown) == 2 and toaster.shown[1].tag == str(CRITICAL.id)
    # Not the owner's hand: no redraw, so Windows hiding toasts at once can never make a show/dismiss loop
    toaster.shown[1].on_dismissed(ToastDismissedEventArgs(ToastDismissalReason.TimedOut))
    toaster.shown[1].on_dismissed(ToastDismissedEventArgs(ToastDismissalReason.ApplicationHidden))
    assert len(toaster.shown) == 2
    toaster.shown[1].on_activated(None)  # the owner taps it
    assert [c(3) for c in clicks] == [ReadCritical(id=CRITICAL.id, seq=3)]  # `Device.send` numbers it
    toasts.apply(state())  # read: device-link sends the state without it
    toaster.shown[1].on_dismissed(ToastDismissedEventArgs(ToastDismissalReason.UserCanceled))  # a late dismissal
    assert len(toaster.shown) == 2 and toaster.removed == [str(CRITICAL.id)]


def click(toast, argument: str = "") -> None:
    toast.on_activated(ToastActivatedEventArgs(arguments=argument))


def drawn():
    toaster, clicks = FakeToaster(), []
    toasts = Toasts(on_click=clicks.append, post=lambda f, *args: f(*args), toaster=toaster, on_voice=clicks.append)
    return toasts, toaster, clicks


def test_stop_toast_and_clear():
    toasts, toaster, clicks = drawn()
    toasts.apply(state(stop=True))
    (toast,) = toaster.shown
    assert toast.tag == "stop" and toast.text_fields == list(STOP_LINES)
    assert [b.content for b in toast.actions] == [CLEAR_STOP] == ["Resume Clark"]
    toasts.apply(state(stop=True))  # the same state again (a reconnect): not drawn twice
    assert len(toaster.shown) == 1
    click(toast, "0")
    sent = clicks[0](5)
    assert (type(sent), sent.seq, sent.set) == (EmergencyStop, 5, False) and sent.at.tzinfo is not None
    toasts.apply(state())  # the stop is cleared (here or elsewhere): the toast goes
    assert toaster.removed == ["stop"] and toasts.shown == {}


def test_approval_toast_per_item_opens_the_app_and_goes(monkeypatch):
    monkeypatch.setattr("clark.device.toast.allow_foreground", lambda: None)
    opened: list = []
    first = ApprovalItem(id=uuid.uuid4(), agent="mail", summary="send a mail to Kim", created_at=AT)
    second = ApprovalItem(id=uuid.uuid4(), agent="web", summary="open a page", created_at=LATER)
    toasts, toaster, clicks = drawn()
    toasts.on_open = opened.append
    toasts.apply(state(approvals=[first, second]))
    assert [t.tag for t in toaster.shown] == [str(first.id), str(second.id)]
    one = toaster.shown[0]
    assert one.text_fields == ["Approval needed · Mail", "send a mail to Kim"]
    assert one.actions == []  # decided in the app, behind its owner checks
    click(one)
    assert opened == ["approval"] and clicks == []
    toasts.apply(state(approvals=[second]))  # the first was decided (on some device): its toast goes alone
    assert toaster.removed == [str(first.id)] and len(toaster.shown) == 2  # nothing redrawn
    assert set(toasts.shown) == {str(second.id)}


def test_high_rise_sounds_normal_rise_silent():
    toasts, toaster, _ = drawn()

    def silent(toast) -> bool:
        return bool(toast.audio and toast.audio.silent)

    toasts.apply(state(reports=1))
    toasts.apply(state(reports=2))  # normal reports only: a new count, silent
    assert [t.text_fields for t in toaster.shown] == [["New reports: 1"], ["New reports: 2"]]
    assert [silent(t) for t in toaster.shown] == [True, True]
    toasts.apply(state(reports=3, high=1))  # a rise in high: sounds
    assert toaster.shown[-1].text_fields == ["New reports: 3 (1 high)"] and not silent(toaster.shown[-1])
    toasts.apply(state(reports=4, high=1))  # normal again: silent
    assert silent(toaster.shown[-1])
    count = len(toaster.shown)
    toasts.apply(state(reports=4, high=1))  # the same state: nothing drawn
    assert len(toaster.shown) == count


def ring(state_="ringing", seconds=30) -> Call:
    return Call(
        id=uuid.uuid4(), state=state_, ring_until=datetime.now(UTC) + timedelta(seconds=seconds), device_id=None
    )


def test_ringing_call_draws_incoming_call_toast():
    toasts, toaster, _ = drawn()
    call = ring()
    toasts.apply(state(call=call))
    (toast,) = toaster.shown
    assert toast.tag == "call" and toast.scenario == ToastScenario.IncomingCall
    assert [b.content for b in toast.actions] == ["Answer", "Decline"]
    assert toast.audio.looping and toast.audio.sound == AudioSource.Call  # the looping call sound
    toasts.apply(state(call=call))  # the same state again: not redrawn
    assert len(toaster.shown) == 1
    toasts, toaster, _ = drawn()
    toasts.apply(state(call=ring(seconds=-1)))  # past ring_until: nothing rings
    assert toaster.shown == []


def test_a_missed_call_replaces_the_ring_and_calls_back():
    toasts, toaster, clicks = drawn()
    call = ring()
    toasts.apply(state(call=call, reports=2, high=1))
    assert toaster.shown[-1].text_fields == ["Clark is calling", "1 high report"]
    toasts.apply(state(call=call.model_copy(update={"state": "waiting"})))
    missed = toaster.shown[-1]
    assert missed.tag == "call" and missed.text_fields[0] == "Missed call from Clark" and missed.audio.silent
    assert missed.scenario != ToastScenario.IncomingCall
    click(missed, "0")
    assert clicks == [TalkWanted(about=About(kind="call", id=call.id))]


def test_in_the_app_the_reports_toast_waits():
    toasts, toaster, _ = drawn()
    toasts.apply(state(reports=1), in_app=True)
    assert toaster.shown == []
    toasts.apply(state(reports=1))  # the owner left without reading it
    toasts.apply(state(reports=2), in_app=True)  # back in: the shown one is left alone
    assert len(toaster.shown) == 1 and toaster.removed == []
    toasts.apply(state(), in_app=True)  # read there
    assert toaster.removed == ["reports"]


def test_call_toast_leaves_when_state_drops_it():
    for after in (None, "connected"):
        toasts, toaster, _ = drawn()
        toasts.apply(state(call=ring()))
        toasts.apply(state(call=ring(after) if after else None))
        assert toaster.removed == ["call"] and "call" not in toasts.shown


def test_answer_sends_call_answer_not_queued():
    toasts, toaster, clicks = drawn()
    call = ring()
    toasts.apply(state(call=call))
    click(toaster.shown[0], "0")
    click(toaster.shown[0], "1")
    answer, decline = clicks  # already voice messages: no queue number
    assert isinstance(answer, CallAnswer) and answer.call_id == call.id and answer.at.tzinfo is not None
    assert decline == CallDecline(call_id=call.id)


def test_call_talk_shows_hang_up():
    toasts, toaster, clicks = drawn()
    cid = uuid.uuid4()
    toasts.talk(cid)
    (toast,) = toaster.shown
    assert toast.tag == "talk" and toast.text_fields == ["On a call with Clark"]
    assert [b.content for b in toast.actions] == ["Hang up"]
    click(toast, "0")
    assert clicks == [CallHangup(call_id=cid)]
    toasts.apply(state())  # a state without a call does not take the talk toast
    assert toaster.removed == []
    toasts.talk(None)  # TalkEnd
    assert toaster.removed == ["talk"] and toasts.shown == {}


def test_the_toast_icon_is_the_apps():
    assert ICON.is_file()  # bundled at the same path (build.gradle.kts bundleClark)


def test_a_tap_on_the_reports_opens_the_app_and_reads_nothing(monkeypatch):
    opened = []
    monkeypatch.setattr("clark.device.toast.allow_foreground", lambda: None)
    monkeypatch.setattr("os.startfile", lambda path, **kw: opened.append((path, kw["arguments"])))
    # as installed, wherever the tests run
    monkeypatch.setattr(toast, "REPO_ROOT", Path("C:/Clark/app/resources/clark"))
    toasts, toaster, clicks = drawn()
    toasts.apply(state(reports=2))
    click(toaster.shown[0])
    # at the conversation, also when the app was not running
    assert opened == [(Path("C:/Clark/Clark.exe"), "--chat")] and clicks == []
    monkeypatch.setattr(toast, "REPO_ROOT", Path("C:/clark"))  # a checkout near the drive's root: nothing to open
    click(toaster.shown[0])
    assert len(opened) == 1


def test_an_alarm_without_a_link_is_drawn_silent():
    (alarm,) = toasts_for(state(critical=[CRITICAL]), {}, linked=False)
    assert alarm.alarm is False and alarm.silent and alarm.click(3) == ReadCritical(id=CRITICAL.id, seq=3)
