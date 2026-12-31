"""Clark's notifications on Windows. `toasts_for` decides which show; `Toasts` keeps them. The Clark app draws
them as its own cards (D-GF, `overlay.py`); while it does not run they are Windows' own toasts, which follow Windows'
notification settings.

One toast per kind, identified by tag and group, so a new count replaces the old toast and never stacks: `reports`,
`core` (Core is down) and one per critical report (its id). The AUMID `Clark.Device` is registered by
`python -m clark.device signin` (windows-toasts' register_hkey, with an activator so clicks reach the running app).
"""

import ctypes
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from windows_toasts import (
    AudioSource,
    InteractableWindowsToaster,
    Toast,
    ToastActivatedEventArgs,
    ToastAudio,
    ToastButton,
    ToastDismissalReason,
    ToastScenario,
)

from clark.common.runtime import REPO_ROOT
from clark.protocol.contracts import (
    About,
    CallAnswer,
    CallDecline,
    CallHangup,
    EmergencyStop,
    NotifyState,
    ReadCritical,
    TalkWanted,
)
from clark.screen.win32 import APP_ID, TOAST_GROUP

log = logging.getLogger("clark.device")

# The toasts' icon: the app's clark.ico, at this path in a checkout and in the installed tree (build.gradle.kts
# bundleClark).
ICON = REPO_ROOT / "clients" / "ui" / "desktop" / "icons" / "clark.ico"
REPORTS_TEXT = "New reports: {n}"
REPORTS_HIGH_TEXT = "New reports: {n} ({high} high)"
CORE_TEXT = "Clark Core is not responding"
STOP_LINES = ("Emergency stop is on", "Agents and device control are stopped.")
APPROVAL_TITLE = "Approval needed · {agent}"
MISSED_LINES = ("Missed call from Clark", "Clark will call again.")
CRITICAL_BUTTON = "OK"
CLEAR_STOP = "Resume Clark"
CALL_BACK = "Call back"
CALL_TEXT = "Clark is calling"
ANSWER, DECLINE = "Answer", "Decline"
TALK_TEXT = "On a call with Clark"
HANG_UP = "Hang up"
ASFW_ANY = 0xFFFFFFFF  # WinUser.h: any process may take the foreground
FULL_SCREEN = (2, 3, 4)  # shellapi.h QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE


@dataclass(frozen=True)
class Tap:
    """A click's queued message, numbered when `Device.send` calls it with the next number. A plain function would make
    two equal toasts differ, and a toast already shown is not drawn again."""

    kind: type
    value: object  # the `id` of a ReadCritical, `set` of an EmergencyStop

    def __call__(self, seq: int) -> ReadCritical | EmergencyStop:
        if self.kind is EmergencyStop:  # the tap's own time orders it against other stops (the link compares)
            return EmergencyStop(set=self.value, at=datetime.now(UTC), seq=seq)  # type: ignore[arg-type]
        return ReadCritical(id=self.value, seq=seq)  # type: ignore[arg-type]


@dataclass(frozen=True)
class CallTap:
    """A call button's voice message: sent on the live link (`on_voice`), never queued."""

    kind: type[CallAnswer | CallDecline | CallHangup | TalkWanted]
    call_id: UUID

    def __call__(self) -> CallAnswer | CallDecline | CallHangup | TalkWanted:
        if self.kind is TalkWanted:  # Call back: a talk about the missed call
            return TalkWanted(about=About(kind="call", id=self.call_id))
        if self.kind is CallAnswer:  # the tap's own time: a late link still counts
            return CallAnswer(call_id=self.call_id, at=datetime.now(UTC))
        return self.kind(call_id=self.call_id)  # type: ignore[call-arg]


@dataclass(frozen=True)
class ToastAction:
    """Show (replace) the toast `tag`, or remove it when `lines` is empty. `click(seq)` is the message sent when the
    toast itself is clicked; `buttons` are (label, tap) pairs, a button's tap sent when it is clicked. `silent` (a
    reports toast without a new high report, a missed call) is not part of the identity: a state shown again is not
    redrawn."""

    tag: str
    lines: tuple[str, ...] = ()
    alarm: bool = False
    click: Tap | None = None
    buttons: tuple[tuple[str, Tap | CallTap], ...] = ()
    high: int = 0  # reports toast: the high count it shows
    silent: bool = field(default=False, compare=False)
    place: str | None = None  # a click opens the app there: "chat", "approval" or "" (as it is); None: it does not
    incoming: bool = False  # the call toast: IncomingCall scenario, sound looping


def toasts_for(
    state: NotifyState, shown: dict[str, ToastAction], linked: bool = True, in_app: bool = False
) -> list[ToastAction]:
    """What to change so the screen shows `state`, given the toasts shown now (tag -> its action). `in_app`: the owner
    is in the app's window, where the reports are read: their toast is neither drawn nor changed, only taken away."""
    want: dict[str, ToastAction] = {}
    if state.reports.count:
        n, high = state.reports.count, state.reports.high
        text = REPORTS_HIGH_TEXT.format(n=n, high=high) if high else REPORTS_TEXT.format(n=n)
        before = shown.get("reports")
        if not in_app:
            want["reports"] = ToastAction(
                "reports", (text,), place="chat", high=high, silent=high <= (before.high if before else 0)
            )
        elif before:
            want["reports"] = before
    if state.stop:
        want["stop"] = ToastAction("stop", STOP_LINES, buttons=((CLEAR_STOP, Tap(EmergencyStop, False)),))
    for a in state.approvals:
        agent = a.agent.replace("-", " ").replace("_", " ").capitalize()
        # No Approve here: the app decides it through ui-api and its owner checks
        want[str(a.id)] = ToastAction(str(a.id), (APPROVAL_TITLE.format(agent=agent), a.summary), place="approval")
    if state.core_down:
        want["core"] = ToastAction("core", (CORE_TEXT,), place="")
    call = state.call
    if call and call.state == "ringing" and call.ring_until > datetime.now(UTC):
        n = state.reports.high
        high = (f"{n} high report{'' if n == 1 else 's'}",) if n else ()
        want["call"] = ToastAction(
            "call",
            (CALL_TEXT, *high),
            incoming=True,
            buttons=((ANSWER, CallTap(CallAnswer, call.id)), (DECLINE, CallTap(CallDecline, call.id))),
        )
    elif call and call.state == "waiting":
        want["call"] = ToastAction(
            "call", MISSED_LINES, place="", silent=True, buttons=((CALL_BACK, CallTap(TalkWanted, call.id)),)
        )
    for e in state.critical:
        want[str(e.id)] = ToastAction(
            str(e.id), (e.body,), alarm=linked, silent=not linked, click=Tap(ReadCritical, e.id)
        )
    return [a for tag, a in want.items() if shown.get(tag) != a] + [
        ToastAction(tag) for tag in shown if tag not in want and tag not in ("talk", "note")
    ]


def quiet_now() -> bool:
    """Whether a new notification keeps quiet (no card in the corner, no sound; it waits at the tray icon): Windows' Do
    Not Disturb is on, or an app fills the screen, a game or a presentation. Unknown counts as no: nothing is held
    back."""
    try:
        from winrt.windows.ui.notifications import (
            ToastNotificationManager,
            ToastNotificationMode,
        )

        manager = ToastNotificationManager.get_default()
        if manager is not None and manager.notification_mode != ToastNotificationMode.UNRESTRICTED:
            return True
        state = ctypes.c_int()
        failed = ctypes.WinDLL("shell32").SHQueryUserNotificationState(ctypes.byref(state))
        return failed == 0 and state.value in FULL_SCREEN
    except Exception:
        log.exception("Do Not Disturb could not be read: the notification shows")
        return False


def allow_foreground() -> None:
    """The click gave this process the right to the foreground; the app's process takes it."""
    ctypes.WinDLL("user32").AllowSetForegroundWindow(ctypes.c_uint32(ASFW_ANY))


def open_app(place: str) -> None:
    """Starts the Windows app at `place` ("chat", "approval" or "" for as it is). Its own exe, not the Start menu
    shortcut: only a program surely takes the argument. The app that runs already is told by the second one (Overlay.kt
    `handOff`)."""
    if len(REPO_ROOT.parents) < 3:  # a checkout near the drive's root: not installed
        log.warning("the Clark app could not be opened: %s is not an installed Clark", REPO_ROOT)
        return
    app = REPO_ROOT.parents[2]  # <app>/app/resources/clark (build.gradle.kts bundleClark)
    try:
        os.startfile(app / "Clark.exe", arguments=f"--{place}" if place else "", cwd=app)
    except OSError as e:  # a checkout: not installed
        log.warning("the Clark app could not be opened: %r", e)


def _ms() -> int:
    return time.time_ns() // 1_000_000


class Toasts:
    """Keeps what `toasts_for` shows, and draws it with windows-toasts while `native` (the Clark app is away; otherwise
    `Overlay` sends `shown` to the app, with `marks`). Its methods run on the event loop; windows-toasts calls back on a
    WinRT thread, so every callback goes through `post` (`loop.call_soon_threadsafe`): `on_click(message)` and the
    alarm's redraw. `toaster` is replaceable in tests."""

    def __init__(
        self,
        on_click: Callable[[Tap], None],
        post: Callable,
        toaster=None,
        on_voice: Callable[[CallAnswer | CallDecline | CallHangup | TalkWanted], object] = lambda m: None,
        quiet: Callable[[], bool] = quiet_now,
    ):
        self.toaster = toaster or InteractableWindowsToaster("Clark", APP_ID)
        self.toaster.clear_toasts()  # an earlier run's toasts: this run draws the current state afresh
        self.shown: dict[str, ToastAction] = {}
        self.state: NotifyState | None = None  # the last state drawn
        self.linked, self.in_app = True, False
        self.on_open: Callable[[str], object] = open_app  # a click that opens the app; `Overlay` tells a running one
        self.on_click = on_click
        self.post = post
        self.on_voice = on_voice  # a call tap's message, sent on the live link
        self.native = True
        self.marks: dict[
            str, tuple[int, bool]
        ] = {}  # not native: tag -> when it changed (Unix ms), whether it is quiet
        self.quiet = quiet
        self.ping: Callable[[], object] = lambda: None  # the notification sound; `Overlay` plays it

    def apply(self, state: NotifyState, linked: bool = True, in_app: bool = False) -> None:
        self.state, self.linked, self.in_app = state, linked, in_app
        for action in toasts_for(state, self.shown, linked, in_app):
            self._change(action)

    def note(self, text: str) -> None:
        """One line that stays until the owner takes it away or the next replaces it: why nothing happened."""
        self._change(ToastAction("note", (text,)))

    def use_native(self, native: bool) -> None:
        """The app came (False) or went (True): what shows moves to the other side without a sound or a second banner.
        Only a ring stays in sight."""
        if native == self.native:
            return
        self.native = native
        for action in self.shown.values():
            if native:
                toast = self._toast(action)
                if not action.incoming:
                    toast.suppress_popup, toast.audio = True, ToastAudio(silent=True)
                self.toaster.show_toast(toast)
            else:
                self.toaster.remove_toast(Toast(tag=action.tag, group=TOAST_GROUP))
                self.marks[action.tag] = (_ms(), not action.incoming)

    def _change(self, action: ToastAction) -> None:
        if action.lines:
            if self.native:
                self.toaster.show_toast(self._toast(action))  # same tag and group: replaces the shown one
            else:
                quiet = self.quiet()
                self.marks[action.tag] = (_ms(), quiet)
                if not (quiet or action.silent or action.incoming):  # a ring loops a sound of its own
                    self.ping()
            self.shown[action.tag] = action
        else:
            if self.native:
                self.toaster.remove_toast(Toast(tag=action.tag, group=TOAST_GROUP))
            del self.shown[action.tag]

    def talk(self, call_id: UUID | None) -> None:
        """A call's talk opened (its id) or ended (None): "On a call with Clark" with Hang up, until `TalkEnd`."""
        if call_id:
            self._change(ToastAction("talk", (TALK_TEXT,), buttons=((HANG_UP, CallTap(CallHangup, call_id)),)))
        elif "talk" in self.shown:
            self._change(ToastAction("talk"))

    def dismissed(self, action: ToastAction, reason: ToastDismissalReason) -> None:
        """A critical report repeats until the owner reads it: an alarm the owner swiped away (UserCanceled)
        is drawn again at once while it is still the one shown, i.e. still unread. Only the owner's own dismissal
        redraws, so a repeat always takes the owner's hand and can never spin by itself. ApplicationHidden is this app's
        own replace or remove (or Windows hiding it, which leaves it in Action Center); an Alarm toast does not time
        out, and a TimedOut one also stays in Action Center."""
        if reason != ToastDismissalReason.UserCanceled or self.shown.get(action.tag) != action:
            return
        del self.shown[action.tag]
        if self.state is not None:
            self.apply(self.state, self.linked, self.in_app)

    def _toast(self, action: ToastAction) -> Toast:
        def activated(args: ToastActivatedEventArgs) -> None:
            """A button's argument is its index; anything else is a click on the toast itself."""
            arg = (args.arguments if args else None) or ""
            tap = action.buttons[int(arg)][1] if arg.isdigit() and int(arg) < len(action.buttons) else action.click
            if isinstance(tap, CallTap):
                self.post(self.on_voice, tap())
            elif tap:
                self.post(self.on_click, tap)
            elif action.place is not None:
                allow_foreground()  # here, on the click's own thread
                self.post(self.on_open, action.place)

        toast = Toast(
            list(action.lines),
            tag=action.tag,
            group=TOAST_GROUP,
            on_activated=activated if action.click or action.buttons or action.place is not None else None,
        )
        if action.silent:
            toast.audio = ToastAudio(silent=True)
        for i, (label, _) in enumerate(action.buttons):
            toast.AddAction(ToastButton(label, str(i)))
        if action.incoming:
            toast.scenario = ToastScenario.IncomingCall  # stays up and expanded; Windows needs the buttons
            toast.audio = ToastAudio(AudioSource.Call, looping=True)  # Windows' looping ring tone
        if action.alarm:
            # Alarm loops its sound until acted on; Windows ignores the scenario on a toast without a button.
            toast.scenario = ToastScenario.Alarm
            toast.AddAction(ToastButton(CRITICAL_BUTTON, "read"))
            toast.on_dismissed = lambda args: self.post(self.dismissed, action, args.reason)
        return toast
