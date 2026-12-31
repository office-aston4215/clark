"""The device app's WebSocket to `device-link`: the owner's hosted session, notifications and state.

`Device.run` keeps one connection open for the life of the process: hello, welcome, then this computer's full state
(device-link may have lost a state message with the old connection), then only the fields that change. The access
token is refreshed before it expires and sent as `auth`; the refresh token rotates, so every new session is stored
in keyring at once. The app's `ui-token` refreshes this same session: both refresh under `session_lock`, each from
the refresh token stored last. After any drop it connects again after a backoff (RECONNECT_FIRST_SECONDS
doubling to RECONNECT_MAX_SECONDS, back to the first after a welcome), never a count limit (D-Z); a refused refresh
token or a close that ends the session (`contracts.SIGNED_OUT`) waits for a new sign-in instead.
"""

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import msvcrt
import os
import time
import winreg
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import keyring
import pywintypes
import win32api
import win32security
from pydantic import BaseModel, ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from clark.common import files, hosted
from clark.common.config import KEYRING_SERVICE, current
from clark.common.http_pool import PROBE_TIMEOUT_SECONDS
from clark.device import outbox
from clark.protocol.contracts import (
    EXPIRED,
    OUTDATED,
    PROTOCOL,
    QUEUED,
    REFUSED,
    SIGNED_OUT,
    Ack,
    Act,
    Auth,
    BinaryFrame,
    Bye,
    Capability,
    ControlEnd,
    ControlReady,
    ControlStart,
    EmergencyStop,
    FileRequest,
    FileResult,
    Hello,
    Look,
    Looked,
    Notify,
    NotifyState,
    Observe,
    Say,
    SayLocal,
    State,
    Stop,
    TalkEnd,
    TalkStart,
    Tokens,
    Welcome,
    ask_types,
    from_link,
)
from clark.protocol.device import REFRESH_MARGIN_SECONDS
from clark.protocol.voice_link import (
    MAX_RELAY_DELAY_SECONDS,
    RECONNECT_FIRST_SECONDS,
    RECONNECT_MAX_SECONDS,
)
from clark.screen import notice
from clark.screen.control import CONTROL_PORT, serve_control, serve_look

if TYPE_CHECKING:
    from clark.device.voice import DeviceVoice
    from clark.screen.act import Desktop

log = logging.getLogger("clark.device")

SIGNIN_POLL_SECONDS = 1  # a dead session looks for a new sign-in this often (a local keyring read)
REFRESH_RETRY_SECONDS = 1  # a failed refresh is tried again this soon while the token still lasts
SESSION_KEY = "device.session"  # keyring clark.core: the hosted session as JSON
LOOPBACK = ("127.0.0.1", "localhost")  # the only hosts a plain ws:// url may name (the Main Computer's own link)
VOICE_DOWN = (TalkStart, TalkEnd, Tokens, Say, SayLocal, Stop)  # `voice`'s messages, for `Device.voice`
CONTROL_DOWN = (ControlStart, Observe, Act, ControlEnd, Look)  # a controller's messages, for the control session
CAPABILITIES: list[Capability] = ["voice", "control", "files"]  # Windows has no phone notifications or location
# `computer-use` on this PC (its self-probe path): while it answers, this app never takes control (D-CU)
COMPUTER_USE_ALIVE = f"http://127.0.0.1:{CONTROL_PORT}/alive"
# Windows retries a refused loopback connect for about 2 s; a listener there accepts in the kernel at once
COMPUTER_USE_CONNECT_SECONDS = 0.5


async def computer_use_running() -> bool:
    """Whether anything listens on computer-use's port. An HTTP request, not a bare TCP connect: websockets logs a
    connection closed before its request as an error, while computer-use keeps its `/alive` answers out of its log.
    A connection that opened counts as running whatever follows: two executors must never fight."""
    timeout = httpx.Timeout(PROBE_TIMEOUT_SECONDS, connect=COMPUTER_USE_CONNECT_SECONDS)
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as http:
            await http.get(COMPUTER_USE_ALIVE)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return False
    except httpx.HTTPError:
        pass
    return True


def stale_mic(data: str | bytes, age: float) -> bool:
    """A microphone frame queued longer than the relay's live-audio deadline: never sent late (the relay ends a talk
    that falls this far behind, so the frame could only arrive in the wrong place)."""
    return isinstance(data, bytes) and data[:1] == bytes([BinaryFrame.MIC]) and age > MAX_RELAY_DELAY_SECONDS


def _session_ended(task: asyncio.Task) -> None:
    """A control session's task is never awaited by the link: its failure is logged here."""
    if not task.cancelled() and (e := task.exception()) is not None:
        log.error("the control session failed", exc_info=e)


def refused(e: hosted.HostedError) -> bool:
    """True when the hosted project itself refused the refresh token (GoTrue's own 4xx, not 408/429 or a proxy's):
    retrying it would only spend the per-IP auth limits the owner's phone shares."""
    return e.gotrue and e.status is not None and 400 <= e.status < 500 and e.status not in (408, 429)


def config_path() -> Path:
    """url, device id and the hosted project's public key: no secrets. Like `common.config`: LOCALAPPDATA must be
    set."""
    return Path(os.environ["LOCALAPPDATA"]) / "Clark" / "device.json"


def check_urls(url: str, hosted_url: str) -> None:
    """ValueError unless the token can only travel encrypted or stay on this computer: device-link over wss://
    (ws:// only to 127.0.0.1 or localhost), the hosted project over https://."""
    link = urlsplit(url)
    if not (link.scheme == "wss" or (link.scheme == "ws" and link.hostname in LOOPBACK)):
        raise ValueError(f"device-link url must be wss://, or ws:// to 127.0.0.1 or localhost: {url}")
    if urlsplit(hosted_url).scheme != "https":
        raise ValueError(f"the hosted sign-in url must be https://: {hosted_url}")


def load_session() -> hosted.Session | None:
    """The stored session, without an access token: `expires_at` 0 makes the first connection refresh it."""
    raw = keyring.get_password(KEYRING_SERVICE, SESSION_KEY)
    if not raw:
        return None
    try:
        stored = json.loads(raw)
        return hosted.Session("", str(stored["refresh_token"]), 0, str(stored["user_id"]))
    except (ValueError, TypeError, KeyError):  # an older or damaged entry: not signed in (its content never logged)
        global _unreadable
        if raw != _unreadable:  # once per entry: `_new_session` reads keyring every second
            log.warning(
                "keyring clark.core/%s is unreadable; sign in again: python -m clark.device signin", SESSION_KEY
            )
            _unreadable = raw
        return None


_unreadable: str | None = None  # the last unreadable keyring entry, so it is logged once


def save_session(session: hosted.Session) -> None:
    """Only what resumes the session: the refresh token and the user id, well under Credential Manager's 2560-byte
    blob (the access JWT alone can come near it); the access token lives in memory only."""
    keyring.set_password(
        KEYRING_SERVICE, SESSION_KEY, json.dumps({"refresh_token": session.refresh_token, "user_id": session.user_id})
    )


@contextlib.contextmanager
def session_lock():
    """One refresh of the shared session at a time across processes (`device` and the app's `ui-token`): a refresh
    token rotates, and the hosted project ends the whole session when a spent one is used again."""
    path = config_path().with_name("session.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # retries for 10 s, then OSError
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def refresh_stored(config: dict) -> hosted.Session | None:
    """A new access token from the stored session, stored again before it is returned (the old refresh token is
    spent); None when nothing is stored."""
    with session_lock():
        if (stored := load_session()) is None:
            return None
        session = hosted.refresh(config["hosted_url"], config["publishable_key"], stored.refresh_token)
        save_session(session)
        return session


def load_config() -> dict | None:
    """device.json, its urls checked before any token is sent; None when this computer was never signed in."""
    path = config_path()
    if not path.exists():
        return None
    config = json.loads(path.read_text(encoding="utf-8"))
    config["url"] = current(config["url"])
    if config["hosted_url"] == hosted.OLD_HOSTED_URL:  # its session is refused there: the owner signs in again
        config |= {"hosted_url": hosted.HOSTED_URL, "publishable_key": hosted.HOSTED_KEY}
    check_urls(config["url"], config["hosted_url"])
    return config


def save_config(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def user_sid() -> str:
    """The current Windows user's SID string (pywintypes.error when it cannot be read)."""
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    return win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])


def hardware_id() -> str | None:
    """This install's identity: the PC's `MachineGuid` (64-bit registry view: a 32-bit one would be redirected) and
    the Windows user's SID, hashed together, so two profiles on one PC are two devices and neither value leaves this
    PC. device-link hashes it again, so a reinstall of this app keeps its device row. None when it cannot be read."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as key:
            guid = str(winreg.QueryValueEx(key, "MachineGuid")[0])
        return hashlib.sha256(f"{guid}:{user_sid()}".encode()).hexdigest()
    except (OSError, pywintypes.error):
        return None


def set_stop(seq: int) -> EmergencyStop:
    """The owner sets the emergency stop now (Ctrl+Copilot): the queued message `Device.send` numbers."""
    return EmergencyStop(seq=seq, set=True, at=datetime.now(UTC))


class Device:
    """`config`: url, device_id, name, hosted_url, publishable_key (device.json). `on_notify(state)` is called
    for every notify; `update(fields)` and `send(factory)` are called on the event loop's thread.

    `send(factory)` queues a numbered message: `factory(seq)` makes it with the next number of the persistent queue
    (`outbox`: its id survives a restart, a fresh install makes a new one). It stays there until device-link answers
    `Ack` with a number at or past it, and every connection sends all of `outbox` again. Voice and control messages
    and frames (`live`) are never kept across a drop."""

    def __init__(
        self,
        config: dict,
        session: hosted.Session,
        on_notify: Callable[[NotifyState], None],
        box: outbox.Outbox | None = None,
    ):
        self.config = config
        self.session = session
        self.on_notify = on_notify
        self.on_linked: Callable[[bool], None] = lambda up: None  # device-link's welcome came, or its connection ended
        self.current: dict = {}  # this computer's state, sent whole on every connection
        self.dirty: dict = {}  # changed while connected, not sent yet
        # numbered messages: kept across drops and restarts until acked
        self.outbox = box or outbox.Outbox(outbox.OUTBOX_PATH)
        # kept across restarts, new for a fresh install: device-link keeps `last_seq` per queue id
        self.queue = self.outbox.queue
        self.sent_seq = 0  # the last of `outbox` this connection has sent
        self.live: deque[tuple[float, str | bytes]] = deque()  # (queued at, a voice or control message or frame)
        self.voice: DeviceVoice | None = None  # `handle(message)`, `frame(data)`, `link_lost()`
        self.desktop: Desktop | None = None  # for control sessions; None: this computer cannot be controlled
        self.owner = notice.OwnerInput()  # the owner's input, recorded by the device app's hooks
        self.stopped = asyncio.Event()  # set by device-link's ControlEnd(stopped): the emergency stop
        self.control: asyncio.Queue | None = None  # the open control session's messages; None ends it
        self.controlling: asyncio.Task | None = None
        self.looking: asyncio.Task | None = None  # the last `device_look` being answered
        self.filing: set[asyncio.Task] = set()  # the FileRequests being answered (a reference keeps each task alive)
        self.wake = asyncio.Event()
        self.connected = False
        self.problem: str | None = None

    def _linked(self, up: bool) -> None:
        self.connected = up
        try:
            self.on_linked(up)
        except Exception:  # a toast that failed to draw must not end the link
            log.exception("the link's state was not shown")

    def update(self, fields: dict) -> None:
        changed = {k: v for k, v in fields.items() if self.current.get(k) != v}
        self.current.update(changed)
        if changed and self.connected:  # while disconnected, the next connection sends the full state
            self.dirty.update(changed)
            self.wake.set()

    def send(self, factory: Callable[[int], QUEUED]) -> None:
        self.outbox.add(factory)
        self.wake.set()

    def stop_callback(self, loop: asyncio.AbstractEventLoop) -> Callable[[], object]:
        """For a thread that is not the event loop's (a key hook): queues `set_stop` on the loop."""
        return lambda: loop.call_soon_threadsafe(self.send, set_stop)

    def send_voice(self, message: BaseModel | bytes) -> bool:
        """A voice or control message or frame; dropped while disconnected (`voice` ends the talk then, device-link
        the control session). Returns whether it was queued."""
        if not self.connected:
            return False
        self.live.append((time.monotonic(), message if isinstance(message, bytes) else message.model_dump_json()))
        self.wake.set()
        return True

    async def run(self) -> None:
        dead = None  # a refresh token the hosted project refused: wait for another
        wait = RECONNECT_FIRST_SECONDS
        while True:
            try:
                if dead is not None:  # inside the try: a keyring error while waiting is logged and retried too
                    self.session = await self._new_session(dead)
                    dead = None
                await self._connection()
            except ConnectionClosed as e:
                rcvd = e.rcvd
                code = rcvd.code if rcvd else None
                if rcvd is not None and code == REFUSED and rcvd.reason in SIGNED_OUT:
                    # Removed on the Devices page, or another user's session: a hello with it would only bring the
                    # device back (or be refused forever). Ended like a refused refresh token.
                    self._failed(
                        f"device-link ended this device's session ({rcvd.reason}); waiting for a new "
                        "sign-in: python -m clark.device signin"
                    )
                    dead = self.session.refresh_token
                else:
                    if code == EXPIRED:
                        self.session = dataclasses.replace(self.session, expires_at=0)  # refresh before the next hello
                    if code == OUTDATED:  # retried (D-Z): the owner may update meanwhile
                        self._failed("update Clark on this computer: run a newer Clark-Setup-<version>.exe")
                    else:
                        self._failed(f"connection closed ({code} {e.rcvd.reason if e.rcvd else ''})")
            except hosted.HostedError as e:
                if refused(e):
                    # A refused refresh token is dead: wait for a new sign-in instead (not a cap: it cannot work).
                    self._failed(
                        f"the hosted session was refused ({e.reason}); waiting for a new sign-in: "
                        "python -m clark.device signin"
                    )
                    dead = self.session.refresh_token
                else:  # 408, 429, 5xx, or a 4xx that is not GoTrue's (a proxy): the token may still be good
                    self._failed(f"token refresh failed ({e.reason}, {e.status})")
            except (OSError, WebSocketException, httpx.HTTPError, ValueError) as e:  # network, handshake, contract
                # A ValidationError's repr can quote server text (a critical body): its kind only.
                self._failed(f"connection failed: {type(e).__name__ if isinstance(e, ValidationError) else repr(e)}")
            except Exception as e:  # any other error ends this attempt only; cancellation (shutdown) passes
                if self._failed(f"unexpected error: {e!r}"):
                    log.exception("unexpected error in the device link")
            finally:
                if self.connected:  # a welcome came: the next wait starts again from the first
                    wait = RECONNECT_FIRST_SECONDS
                    self._linked(False)
                self.live = deque()  # a new one: what still answers this link finds it gone (`_replier`)
                if self.control is not None:  # the controller is gone with the link: release at once
                    self.control.put_nowait(None)
                    self.control = None
                if self.voice is not None:
                    try:
                        self.voice.link_lost()
                    except Exception:  # the app goes on reconnecting
                        log.exception("closing the voice conversation failed")
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECONNECT_MAX_SECONDS)

    async def _new_session(self, dead: str) -> hosted.Session:
        """The session a new `signin` stores, checked every SIGNIN_POLL_SECONDS (a local keyring read, no request).
        The ended one is removed from keyring first, so a restart of the app does not bring it back."""
        while True:
            session = load_session()
            if session is not None and session.refresh_token != dead:
                log.info("a new sign-in was found")
                return session
            if session is not None:
                keyring.delete_password(KEYRING_SERVICE, SESSION_KEY)
            await asyncio.sleep(SIGNIN_POLL_SECONDS)

    def _failed(self, problem: str) -> bool:
        """Logged once per run of the same failure: a refused device keeps retrying (no cap, D-Z). True when it was
        logged now."""
        if problem == self.problem:
            return False
        log.warning("%s; retrying", problem)
        self.problem = problem
        return True

    async def _connection(self) -> None:
        if self.session.expires_at - REFRESH_MARGIN_SECONDS <= time.time():
            await self._refresh()
        if (config := self._moved()) is not None:
            log.info("signed in to another Main PC")
            self.config = config
            await self._refresh()  # the session stored with it
        self.outbox.serve(f"{self.session.user_id} {self.config['url']}")
        self.queue = self.outbox.queue
        async with connect(self.config["url"], max_size=None) as ws:  # no size cap on the owner's link (D-Z)
            await ws.send(
                Hello(
                    token=self.session.access_token,
                    device_id=self.config["device_id"],
                    name=self.config["name"],
                    platform="windows",
                    protocol=PROTOCOL,
                    hardware_id=hardware_id(),
                    capabilities=CAPABILITIES,
                    queue=self.queue,
                ).model_dump_json()
            )
            welcome = from_link.validate_json(await ws.recv())
            if isinstance(welcome, Bye):  # refused: the close follows, and its code and reason decide (`run`)
                welcome = from_link.validate_json(await ws.recv())
            if not isinstance(welcome, Welcome):
                raise ValueError(f"expected welcome, got {welcome.type}")  # noqa: TRY004 - a contract violation
            if welcome.device_id != UUID(self.config["device_id"]):  # a hand-edited id may be uppercase
                # device-link matched this PC's hardware to an older row (a reinstall): that id is this device's now
                self.config["device_id"] = str(welcome.device_id)
                save_config(self.config)
                log.info("device-link gave this device its earlier id")
            if self.problem is not None:
                log.info("connected again")
            self.problem = None
            self.dirty = {}
            self.sent_seq = 0  # every unacked message goes again on a new connection
            self.wake.set()  # ... and the sender looks at once
            self._linked(True)
            self.current["control"] = None if self.desktop is None else True  # there is no switch on a computer
            await ws.send(State(**self.current).model_dump_json())
            tasks = [
                asyncio.create_task(c)
                for c in (self._receive(ws), self._sender(ws), self._refresher(ws), self._mover())
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            for task in done:
                task.result()  # raises the reason the connection ended

    async def _receive(self, ws) -> None:
        while True:
            raw = await ws.recv()
            if isinstance(raw, bytes):  # an audio frame (`BinaryFrame`) of local TTS
                if self.voice is not None:
                    try:
                        self.voice.frame(raw)
                    except Exception:  # a malformed frame or a speaker that would not open: not the link's end
                        log.exception("voice frame failed")
                continue
            message = from_link.validate_json(raw)
            if isinstance(message, VOICE_DOWN):
                if self.voice is not None:
                    try:
                        self.voice.handle(message)
                    except Exception:  # a voice failure must not drop the link; logged with its traceback
                        log.exception("voice message %s failed", message.type)
            elif isinstance(message, CONTROL_DOWN):
                await self._control(message)
            elif isinstance(message, Notify):
                try:
                    self.on_notify(message.state)
                except Exception:  # a toast that failed to draw must not drop the link; logged with its traceback
                    log.exception("notification state %s not shown", message.state.version)
            elif isinstance(message, Ack):
                self.outbox.acked(message.seq)
            elif isinstance(message, FileRequest):  # answered off the loop, through the outbox
                task = asyncio.create_task(self._file(message))
                self.filing.add(task)
                task.add_done_callback(self.filing.discard)
            elif message.type in ask_types:  # not offered here (`CAPABILITIES`)
                log.info("device-link asked for %s, which this app does not offer", message.type)
            elif isinstance(message, Bye):
                log.info("device-link closes the connection: %s", message.reason)
            else:
                raise ValueError(f"unexpected {message.type}")

    async def _file(self, request: FileRequest) -> None:
        """One file operation within the request's roots, as on the Main Computer (`files.answer`, D-EU). Its result
        goes through the outbox, so a drop before the ack sends it again."""
        ok, data, code = await asyncio.to_thread(files.answer, request.op, request.args, request.roots)
        self.send(lambda seq: FileResult(seq=seq, request=request.request, ok=ok, data=data, code=code))

    async def _sender(self, ws) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            if self.dirty:
                fields, self.dirty = self.dirty, {}
                await ws.send(State(**fields).model_dump_json())
            for text in self.outbox.items():  # stays until acked: a drop before the ack sends it again
                if (seq := json.loads(text)["seq"]) > self.sent_seq:
                    await ws.send(text)
                    self.sent_seq = seq
            while self.live:
                queued, data = self.live.popleft()
                if stale_mic(data, time.monotonic() - queued):
                    continue
                await ws.send(data)

    def _replier(self) -> Callable[[BaseModel | bytes], Awaitable[None]]:
        """The `send` of a control session or a look: ConnectionError ends it when its link is gone, also when the
        device is connected again by then. The next link has another controller."""
        live = self.live

        async def reply(m: BaseModel | bytes) -> None:
            if self.live is not live or not self.send_voice(m):
                raise ConnectionError("device-link is not connected")

        return reply

    async def _controllable(self) -> bool:
        """Whether this app may take the screen now: `computer-use`, while it runs here, is the one that does."""
        return self.desktop is not None and not await computer_use_running()

    async def _control(self, message) -> None:
        """A controller's message (through device-link) into the open session, or a ControlStart that opens one."""
        if isinstance(message, Look):  # a quick read-only look: no session, never into an open one
            await self._look(message)
            return
        if isinstance(message, ControlEnd) and message.reason == "stopped":
            self.stopped.set()  # before the message is read: the session ends `stopped`
        if self.control is not None:
            self.control.put_nowait(message)
            return
        if not isinstance(message, ControlStart):  # a late message of a session already over
            return
        if not await self._controllable():  # computer-use owns this screen: two executors never fight
            self.send_voice(ControlReady(session=message.session, outcome="control_off"))
            return
        if self.controlling is not None and not self.controlling.done():
            # the session of a dropped link is still releasing (shielded, quick): never two holds at once
            await asyncio.wait([self.controlling])
        desktop = self.desktop
        assert desktop is not None  # `_controllable` is False without one
        self.stopped.clear()  # device-link answers a ControlStart itself while the stop is on
        queue = self.control = asyncio.Queue()
        queue.put_nowait(message)

        async def receive():
            while (m := await queue.get()) is not None:
                yield m

        on_stop, reply = self.stop_callback(asyncio.get_running_loop()), self._replier()

        async def session() -> None:
            try:
                await serve_control(reply, receive(), desktop, self.stopped, on_stop, self.owner)
            finally:
                if self.control is queue:
                    self.control = None

        self.controlling = asyncio.create_task(session())
        self.controlling.add_done_callback(_session_ended)

    async def _look(self, look: Look) -> None:
        def refuse(outcome: Literal["control_off", "busy"]) -> None:
            self.send_voice(Looked.refused(look.seq, outcome))

        desktop = self.desktop
        if self.control is not None:
            refuse("busy")
        elif desktop is None or not await self._controllable():  # computer-use owns this screen
            refuse("control_off")
        else:
            # device-link answers a Look itself while the emergency stop is on: a fresh flag, never `self.stopped`
            # (a stale one from an earlier session)
            self.looking = asyncio.create_task(serve_look(self._replier(), look, desktop, asyncio.Event()))
            self.looking.add_done_callback(_session_ended)

    def _moved(self) -> dict | None:
        """device.json when a sign-in since named another Main PC than this link's."""
        try:
            config = load_config()
        except (OSError, ValueError, KeyError):  # being written, or damaged: the next look tells
            return None
        return config if config is not None and config["url"] != self.config["url"] else None

    async def _mover(self) -> None:
        """Ends a connection to the Main PC before (a local file read)."""
        while self._moved() is None:
            await asyncio.sleep(SIGNIN_POLL_SECONDS)
        raise ConnectionError("signed in to another Main PC")

    async def _refresher(self, ws) -> None:
        while True:
            await asyncio.sleep(max(0.0, self.session.expires_at - REFRESH_MARGIN_SECONDS - time.time()))
            try:
                await self._refresh()
            except (
                httpx.HTTPError,
                hosted.HostedError,
            ) as e:  # unreachable or not final: keep the link while the token lasts
                if (isinstance(e, hosted.HostedError) and refused(e)) or self.session.expires_at <= time.time():
                    raise
                self._failed(f"token refresh failed: {e!r}")
                await asyncio.sleep(REFRESH_RETRY_SECONDS)
                continue
            if self._moved() is not None:  # the token may be the new sign-in's
                raise ConnectionError("signed in to another Main PC")
            await ws.send(Auth(token=self.session.access_token).model_dump_json())

    async def _refresh(self) -> None:
        await asyncio.to_thread(self._refresh_shared)

    def _refresh_shared(self) -> None:
        """Under `session_lock`, from the refresh token stored last: the app's `ui-token` refreshes this session too."""
        with session_lock():
            if (stored := load_session()) is not None:  # a refused one is then the stored one (`dead`)
                self.session = dataclasses.replace(
                    self.session, refresh_token=stored.refresh_token, user_id=stored.user_id
                )
            session = hosted.refresh(
                self.config["hosted_url"], self.config["publishable_key"], self.session.refresh_token
            )
            self.session = session  # the old refresh token is spent: the new one is kept before anything can fail
            try:
                save_session(session)
            except Exception:  # Credential Manager refused it: logged; the next refresh stores its successor
                log.exception(
                    "the refreshed session was not stored in keyring; a restart before the next refresh "
                    "needs a new signin"
                )
