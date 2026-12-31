"""Clark's cards on Windows, drawn by the Windows UI app: every notification (D-GF), a critical report (over the whole
screen, Do Not Disturb or not), a call or talk going on (its sound live) and the control notice (counted only once it
is on screen). `toast.py` decides the notifications.

This process stays the owner of behaviour and timing: it decides which cards show, the app draws them and sends back
the button pressed. The app listens on 127.0.0.1 and writes `{"port": int, "token": str}` to `channel_file()`; both
sides prove they hold the token before anything else goes out, and the token itself never crosses the socket. One
JSON object per line (the app's side is `Overlay.kt`); `mac(label, nonce)` is hex HMAC-SHA256 keyed by the token's
UTF-8 bytes over `label + ":" + nonce`, nonces are 32 hex characters:

handshake
  device -> app  {"type": "hello", "nonce": n1}
  app -> device  {"type": "proof", "nonce": n2, "mac": mac("app", n1)}    the device closes on a wrong mac
  device -> app  {"type": "auth", "mac": mac("device", n2)}               the app closes on a wrong mac
then
device -> app
  {"type": "device"}                                 first: this peer is the device, not a second launch of the app or a
                                                     control notice
  {"type": "show", "tag": str, "nonce": str, "kind": str, ...}   show or replace the card `tag`; a fresh nonce per
                                                     show; the card's fields by kind, below
  {"type": "hide", "tag": str}
  {"type": "level", "value": float}                 the talk's sound now, 0 to 1 (RMS), about 20 a second
  {"type": "open", "place": "chat" | "approval" | ""}   show the app's window, there or as it is (a click on a
                                                     toast; a second launch of the app sends it too)
  {"type": "report", "path": str, "by": str | null}   show this local .html/.pdf file on the Browser page (an Agent's
                                                     `report_show`, a peer of its own, `show_report`)
app -> device
  {"type": "shown", "tag": str, "nonce": str}        that show is on screen (echoes its nonce; answers every show, to
  the
                                                     peer that sent it)
  {"type": "press", "tag": str, "button": str}       an intent: the device acts only on the buttons it gave the card
  {"type": "report", "problem": str | null}          the report has its tab, or why not (to that peer)
  {"type": "active", "value": bool}                  the owner is in the app's window: no reports card meanwhile

Kinds (times are Unix milliseconds; `time` is the header's "HH:MM"):
  toast     title, body?, at, quiet, buttons [{"id", "label"}], place?, keep?
            at the corner for a few seconds, then at the tray icon until it is hidden; `quiet`: at the tray icon at
            once. A click opens the app at `place` ("chat", "approval", "" as it is). `keep`: it stays when its
            connection closes (`announce`)
  call      the same with `until`: rings at the corner until it is hidden; buttons as the toast's
  critical  title, body?, time, linked         buttons confirm (only with a link), dismiss
  in_call   since, muted, state, text?         buttons mute, end
  pill      since, muted, state, text?         buttons mute, end
            `state`: connecting, listening, muted, speaking or paused
  notice    until, purpose?                    no buttons
No owner decision crosses this socket: an approval is decided in the app, through ui-api and its owner checks, and so is
the button "clear_stop"; the device never acts on them from here.

`channel_file()` is read only when it is a plain file (no symlink or reparse point, nor is its folder) owned by this
user.

Without the app (no file, refused, dropped) everything falls back to the native toasts of `toast.py` and the notice
toast of `screen/notice.py`; a failing channel never reaches the device's behaviour. This process makes the sounds: the
alarm while a critical card shows and the link is up, the ring while a call card rings, else Windows' notification sound
for a new card that is neither quiet nor silent.

The control notice goes over a connection of its own (`control_notice`), made by the process that takes control: the
device app, or `computer-use` on the Main Computer, which has no other channel to the app. It is a safety notice: it
counts as shown only once the app says so (`shown`) within `ACK_SECONDS`, and a connection that drops during it hands
the rest of its time to the native toast. The app takes a card away when the connection that showed it closes.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import time
import winsound
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import win32api
import win32security
from pydantic import BaseModel

from clark.common.text import printable
from clark.device.toast import (
    CLEAR_STOP,
    CallTap,
    Tap,
    ToastAction,
    Toasts,
    open_app,
    quiet_now,
)
from clark.protocol.contracts import (
    About,
    CallHangup,
    NotifyState,
    ReadCritical,
    TalkWanted,
)

if TYPE_CHECKING:
    from clark.device.voice import DeviceVoice

log = logging.getLogger("clark.device")

RETRY_SECONDS = 3  # how often a missing or dropped app is looked for again
HANDSHAKE_SECONDS = 5  # the app's proof must come within this
# The app must be reached and report the control notice on screen within this, else the toast shows it. It takes 0.2 to
# 0.6 s (measured 2026-12-26); the rest is for a busy computer. Clark's control waits meanwhile.
ACK_SECONDS = 3.0
RING = r"C:\Windows\Media\Ring01.wav"  # Windows' looping call sound (the IncomingCall toast's default)
REPORT_SECONDS = 20  # the app starts, or gives the report its tab, within this
ALARM = r"C:\Windows\Media\Alarm01.wav"  # Windows' looping alarm sound (the Alarm toast's default)


def channel_file() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Clark" / "overlay.json"


def _plain(path: Path) -> bool:
    """Neither a symlink nor any other reparse point (a junction)."""
    st = os.lstat(path)
    return not stat.S_ISLNK(st.st_mode) and not st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _owner(path: Path):
    sd = win32security.GetFileSecurity(str(path), win32security.OWNER_SECURITY_INFORMATION)
    return sd.GetSecurityDescriptorOwner()


def _me():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    return win32security.GetTokenInformation(token, win32security.TokenUser)[0]


def trusted(path: Path) -> bool:
    """`path` and its folder are plain (no symlink or reparse point) and `path` is owned by this process's user."""
    return _plain(path.parent) and _plain(path) and _owner(path) == _me()


def mac(token: str, label: str, nonce: str) -> str:
    """The handshake's proof that its sender holds `token` (see the module doc)."""
    return hmac.new(token.encode(), f"{label}:{nonce}".encode(), hashlib.sha256).hexdigest()


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _hm(at: datetime) -> str:
    return at.astimezone().strftime("%H:%M")


def _play(sound: str | None) -> None:
    """Loops `sound` (a .wav path) until the next call; None stops it."""
    if sound:
        winsound.PlaySound(sound, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
    else:
        winsound.PlaySound(None, 0)


def _chime() -> None:
    """Windows' own notification sound, as the owner set it (silent when they set none)."""
    winsound.PlaySound("Notification.Default", winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)


Card = dict[str, Any]
Actions = dict[str, Callable[[], object]]


def critical_cards(
    state: NotifyState, click: Callable[[Tap], None], voice: Callable[[BaseModel], object], linked: bool = True
) -> dict[str, tuple[Card, Actions]]:
    """The critical cards for `state`, by tag: each card's fields and its buttons' actions. `click(tap)` queues a
    message, `voice(message)` sends one on the live link (as `toast.py` does)."""
    cards: dict[str, tuple[Card, Actions]] = {}
    for e in state.critical:
        title, _, body = e.body.strip().partition("\n")

        def read(id: UUID = e.id) -> None:
            click(Tap(ReadCritical, id))

        def confirm(id: UUID = e.id) -> None:  # owner rule: Confirm opens a voice talk with Clark, about it
            read(id)
            voice(TalkWanted(about=About(kind="critical", id=id)))

        # without a link no talk can start
        cards[str(e.id)] = (
            {
                "kind": "critical",
                "title": title,
                "body": body.strip() or None,
                "time": _hm(e.created_at),
                "linked": linked,
            },
            {"dismiss": read, **({"confirm": confirm} if linked else {})},
        )
    return cards


def toast_card(action: ToastAction, at: int, quiet: bool, until: datetime | None = None) -> Card:
    """The card of a notification; `until`: a ring's end. A button's id is its index, but for the app's own decision."""
    return {
        "kind": "call" if action.incoming else "toast",
        "title": action.lines[0],
        "body": "\n".join(action.lines[1:]) or None,
        "at": at,
        "quiet": quiet,
        "place": action.place,
        "buttons": [
            {"id": "clear_stop" if label == CLEAR_STOP else str(i), "label": label}
            for i, (label, _) in enumerate(action.buttons)
        ],
        **({"until": _ms(until)} if action.incoming and until else {}),
    }


async def tell_owner(text: str) -> None:
    """`announce`, or Windows' own toast when the app is away. A failure is only logged."""
    from windows_toasts import InteractableWindowsToaster, Toast

    from clark.screen.win32 import APP_ID

    try:
        if not await announce(text):
            InteractableWindowsToaster("Clark", APP_ID).show_toast(Toast([text]))
    except Exception:
        log.exception("the owner could not be told: %s", text)


async def announce(
    text: str,
    path: Callable[[], Path] = channel_file,
    trust: Callable[[Path], bool] = trusted,
    quiet: Callable[[], bool] = quiet_now,
    chime: Callable[[], object] = _chime,
) -> bool:
    """One line from a process that is not the device (the supervisor), as a card that stays after this connection.
    False: the app is away."""
    try:
        async with asyncio.timeout(ACK_SECONDS):
            channel = await connect(path(), trust)
            if channel is None:
                return False
            _, writer = channel
            try:
                hush = quiet()
                card = toast_card(ToastAction("announce", (text,)), _ms(datetime.now(UTC)), hush)
                writer.write(
                    json.dumps(
                        {"type": "show", "tag": "announce", "keep": True, "nonce": secrets.token_hex(16), **card},
                        ensure_ascii=False,
                    ).encode()
                    + b"\n"
                )
                await writer.drain()
            finally:
                writer.close()
        if not hush:
            chime()
        return True
    except Exception as e:  # noqa: BLE001 - the caller shows it another way
        log.warning("overlay: the app could not be told %r (%r)", text, e)
        return False


async def _handshake(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, token: str) -> bool:
    """Both sides prove they hold the token (the module doc); nothing else is sent before the app's proof holds."""
    mine = secrets.token_hex(16)
    writer.write(json.dumps({"type": "hello", "nonce": mine}).encode() + b"\n")
    await writer.drain()
    proof = json.loads(await asyncio.wait_for(reader.readline(), HANDSHAKE_SECONDS))
    theirs = str(proof.get("nonce", ""))
    if (
        proof.get("type") != "proof"
        or len(theirs) < 32
        or not hmac.compare_digest(str(proof.get("mac", "")), mac(token, "app", mine))
    ):
        log.warning("overlay: the listener on the overlay port did not prove the token; not using it")
        return False
    writer.write(json.dumps({"type": "auth", "mac": mac(token, "device", theirs)}).encode() + b"\n")
    await writer.drain()
    return True


async def connect(
    path: Path, trust: Callable[[Path], bool]
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
    """The app's channel after the handshake; None when the listener is not Clark's. Raises when nothing is there."""
    if not trust(path):
        raise ValueError(f"{path} is a link or not this user's")
    channel = json.loads(path.read_text(encoding="utf-8"))
    port, token = int(channel["port"]), str(channel["token"])
    if not 1024 <= port <= 65535 or not token:
        raise ValueError(f"overlay.json names port {port}")
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), HANDSHAKE_SECONDS)
    try:
        if await _handshake(reader, writer, token):
            return reader, writer
    except BaseException:
        writer.close()
        raise
    writer.close()
    return None


async def control_notice(
    seconds: float,
    purpose: str | None = None,
    path: Callable[[], Path] = channel_file,
    trust: Callable[[Path], bool] = trusted,
) -> float:
    """The control notice card for `seconds` (`notice.card`). Returns the seconds the native toast must still show: all
    of them when the app is away or does not report this show on screen within `ACK_SECONDS`, the rest of them when the
    connection drops during the notice, 0 when the card showed the whole time. Cancelled (the owner refused), the card
    goes at once."""
    writer = None
    try:
        async with asyncio.timeout(ACK_SECONDS):
            channel = await connect(path(), trust)
            if channel is None:
                return seconds
            reader, writer = channel
            nonce = secrets.token_hex(16)
            until = _ms(datetime.now(UTC)) + int(seconds * 1000)
            writer.write(
                json.dumps(
                    {
                        "type": "show",
                        "tag": "notice",
                        "nonce": nonce,
                        "kind": "notice",
                        "until": until,
                        "purpose": purpose,
                    },
                    ensure_ascii=False,
                ).encode()
                + b"\n"
            )
            m: dict = {}
            while m.get("type") != "shown" or not hmac.compare_digest(str(m.get("nonce")).encode(), nonce.encode()):
                m = json.loads(await reader.readline())  # a closed connection reads b"": ValueError
        end = time.monotonic() + seconds
        try:
            await asyncio.wait_for(reader.read(), seconds)  # the app says nothing more: this ends when it goes away
        except TimeoutError:
            return 0.0
        except OSError as e:
            log.debug("overlay: the control notice's connection broke: %r", e)
        log.warning("overlay: the app went away during the control notice; the toast shows the rest")
        return max(0.0, end - time.monotonic())
    except Exception as e:  # noqa: BLE001 - whatever failed, the toast shows the notice
        log.warning("overlay: the control notice card was not confirmed on screen (%r); the toast shows it", e)
        return seconds
    finally:
        if writer is not None:
            writer.close()  # the app takes the card away


async def show_report(
    report: Path,
    by: str | None = None,
    path: Path | None = None,
    trust: Callable[[Path], bool] = trusted,
    start: Callable[[str], object] = open_app,
) -> str | None:
    """Shows an HTML or PDF file, made `by` an Agent, in a tab of the app's Browser page on this computer, starting the
    app when it does not run. None once it has the tab, else why not."""
    path, started, end = path or channel_file(), False, time.monotonic() + REPORT_SECONDS
    while True:
        try:
            channel = await connect(path, trust)
            if channel is None:
                return "the listener on the app's port is not Clark's."
            reader, writer = channel
            try:
                writer.write(
                    json.dumps({"type": "report", "path": str(report), "by": by}, ensure_ascii=False).encode() + b"\n"
                )
                await writer.drain()
                line = await asyncio.wait_for(reader.readline(), REPORT_SECONDS)
            finally:
                writer.close()
            if not line:
                return "the Clark app closed the call."
            return printable(str(json.loads(line).get("problem") or ""), newlines=False) or None
        except TimeoutError:
            return "the Clark app did not answer (one from before this feature shows no reports)."
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.debug("report: the app is not reachable: %r", e)
        if not started:
            started = True
            start("background")
        if time.monotonic() >= end:
            return "the Clark app is not running and did not start."
        await asyncio.sleep(1)


class Overlay:
    """The channel to the app and what it shows. `toasts` draws the native fallback; `click(tap)` and `voice(message)`
    are `Toasts`' `on_click` and `on_voice`. `voice_of()` is the device's `DeviceVoice` (None before it is made).
    Everything runs on the event loop."""

    def __init__(
        self,
        toasts: Toasts,
        click: Callable[[Tap], None],
        voice: Callable[[BaseModel], object],
        voice_of: Callable[[], Any] = lambda: None,
        path: Callable[[], Path] = channel_file,
        play: Callable[[str | None], None] = _play,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        trust: Callable[[Path], bool] = trusted,
        chime: Callable[[], object] = _chime,
    ):
        self.chime = chime
        self.toasts, self.click, self.voice, self.voice_of = toasts, click, voice, voice_of
        self.path, self.play, self.now, self.trust = path, play, now, trust
        self.state: NotifyState | None = None
        self.up = False  # the link to device-link
        self.dismissed: set[UUID] = set()  # alarms read here; the server may still list them
        self.writer: asyncio.StreamWriter | None = None
        self.shown: dict[str, Card] = {}  # tag -> the card the app shows
        self.actions: dict[str, Actions] = {}
        self.sound: str | None = None
        self.active = False  # the owner is in the app's window
        toasts.on_open, toasts.ping = self.open, self._ping
        self.closed = asyncio.Event()  # set when the current connection drops

    # --- from the device

    def apply(self, state: NotifyState) -> None:
        """`Device`'s `on_notify`."""
        self.state = state
        self.dismissed &= {e.id for e in state.critical}
        self._draw()

    def linked(self, up: bool) -> None:
        """`Device.on_linked`. Without a link nothing rings: a call cannot be answered, and an alarm read elsewhere
        would sound on here."""
        self.up = up
        self._draw()

    def tap(self, tap: Tap) -> None:
        """A click of a card or a native toast: queued, and an alarm goes at once, whatever the link does."""
        if tap.kind is ReadCritical:
            self.dismissed.add(tap.value)  # type: ignore[arg-type]
        self.click(tap)
        self._draw()

    def _draw(self) -> None:
        if (state := self._now()) is not None:
            if self.writer is not None and state.critical:  # its card; a call waits until it is read, as the talk does
                state = state.model_copy(update={"critical": [], "call": None})
            self.toasts.apply(state, self.up, self.active)
        self.sync()

    def open(self, place: str) -> None:
        """A click on a toast that opens the app: the running one is told, else it is started."""
        if self.writer is not None:
            self._send({"type": "open", "place": place})
        else:
            open_app(place)

    def _now(self) -> NotifyState | None:
        """The state as this device shows it."""
        return self.state and self.state.model_copy(
            update={
                "critical": [e for e in self.state.critical if e.id not in self.dismissed],
                "call": self.state.call if self.up else None,
            }
        )

    def on_call(self, call_id: UUID | None) -> None:
        """`DeviceVoice.on_call`: the native "On a call" toast, only while the app is away."""
        if self.writer is None:
            self.toasts.talk(call_id)

    # --- what shows

    def cards(self) -> dict[str, tuple[Card, Actions]]:
        state = self._now()
        cards = critical_cards(state, self.tap, self.voice, self.up) if state else {}
        until = state.call.ring_until if state and state.call else None
        for tag, action in self.toasts.shown.items():
            cards[tag] = (
                toast_card(action, *self.toasts.marks[tag], until),
                {
                    str(i): (lambda t=tap: self.voice(t())) if isinstance(tap, CallTap) else (lambda t=tap: self.tap(t))
                    for i, (label, tap) in enumerate(action.buttons)
                    if label != CLEAR_STOP
                },
            )
        voice: DeviceVoice | None = self.voice_of()
        talk = voice.talk if voice is not None else None
        if voice is not None and talk is not None:
            mute: Callable[[], None] = lambda v=voice: v.mute(not v.muted)
            card = {"since": voice.opened, "muted": voice.muted, "state": voice.state, "text": voice.said}
            if talk.call_id:
                hangup: Callable[[], object] = lambda id=talk.call_id: self.voice(CallTap(CallHangup, id)())
                cards["talk"] = ({"kind": "in_call", **card}, {"mute": mute, "end": hangup})
            else:
                cards["talk"] = ({"kind": "pill", **card}, {"mute": mute, "end": voice.end})
        return cards

    def sync(self) -> None:
        """Sends what changed since the app last heard; sounds the alarm while a critical shows, rings while a call
        does."""
        if self.writer is None:
            return
        cards = self.cards()
        self.actions = {tag: actions for tag, (_, actions) in cards.items()}
        for tag in [t for t in self.shown if t not in cards]:
            self._send({"type": "hide", "tag": tag})
            del self.shown[tag]
        for tag, (card, _) in cards.items():
            if self.shown.get(tag) != card:
                self._send({"type": "show", "tag": tag, "nonce": secrets.token_hex(16), **card})
                self.shown[tag] = card
        loud = {c["kind"] for c in self.shown.values() if not c.get("quiet")} if self.up else set()
        self._sound(ALARM if "critical" in loud else RING if "call" in loud else None)

    def _ping(self) -> None:
        if self.sound is None:  # Windows plays one sound at a time: never over the ring or the alarm
            try:
                self.chime()
            except Exception:
                log.exception("overlay: the notification sound could not be played")

    def level(self, value: float) -> None:
        """`DeviceVoice.on_level`: only while a talk shows, and only to the app on this computer."""
        if self.writer is not None and "talk" in self.shown:
            self._send({"type": "level", "value": round(value, 3)})

    def _sound(self, sound: str | None) -> None:
        if sound != self.sound:
            self.sound = sound
            try:
                self.play(sound)
            except Exception:
                log.exception("overlay: the sound could not be played")

    def _send(self, message: dict) -> None:
        assert self.writer is not None
        self.writer.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")

    def press(self, tag: str, button: str) -> None:
        action = self.actions.get(tag, {}).get(button)
        if action is None:
            log.warning("overlay: no button %r on card %r", button, tag)
            return
        try:
            action()
        except Exception:
            log.exception("overlay: button %r on card %r failed", button, tag)

    # --- the channel

    async def run(self) -> None:
        """Connects to the app whenever it runs, for the life of the device."""
        while True:
            try:
                await self._session()
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.debug("overlay: the app is not reachable: %r", e)
            except Exception:
                log.exception("overlay: the channel failed")
            finally:
                self._down()
            await asyncio.sleep(RETRY_SECONDS)

    async def _session(self) -> None:
        channel = await connect(self.path(), self.trust)
        if channel is None:
            return
        reader, writer = channel
        try:
            self._up(writer)
            while line := await reader.readline():
                m = json.loads(line)
                if m.get("type") == "press":
                    self.press(str(m.get("tag")), str(m.get("button")))
                elif m.get("type") == "active":
                    self.active = m.get("value") is True
                    self._redraw()
        finally:
            writer.close()

    def _up(self, writer: asyncio.StreamWriter) -> None:
        log.info("overlay: the app draws the cards")
        self.writer, self.shown, self.closed = writer, {}, asyncio.Event()
        self._send({"type": "device"})
        self._redraw(native=False)

    def _down(self) -> None:
        if self.writer is None:
            return
        log.info("overlay: the app went away; native toasts now")
        self.closed.set()
        self.writer, self.shown, self.actions, self.active = None, {}, {}, False
        self._sound(None)
        self._redraw(native=True)

    def _redraw(self, native: bool = False) -> None:
        """After a change of the app's: a toast that cannot be drawn must not end the channel."""
        try:
            self.toasts.use_native(native)
            self._draw()
            voice = self.voice_of()
            call = voice.talk.call_id if voice is not None and voice.talk is not None else None
            self.toasts.talk(call if self.writer is None else None)  # the app has its own card for it
        except Exception:
            log.exception("overlay: the native toasts could not be drawn")
