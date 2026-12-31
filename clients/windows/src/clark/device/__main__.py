"""`python -m clark.device signin [--url URL]` signs this computer in; `python -m clark.device` runs the device app.
`models` fetches the voice model it runs; `key-check` and `system-check` are owner-run checks (the echo and cloud voice
checks are Core's: `python -m clark.voice.checks`).

No database: the app talks only to device-link. Its settings are in %LOCALAPPDATA%\\Clark\\device.json, its hosted
session in keyring `clark.core`/`device.session`.
"""

import argparse
import asyncio
import getpass
import logging
import queue
import socket
import sys
import time
import uuid
from collections.abc import Callable

from pydantic import BaseModel
from windows_toasts.register_hkey_aumid import register_hkey

from clark.common import hosted
from clark.common.config import api_host
from clark.common.logs import start_logging
from clark.common.text import printable
from clark.common.wsl import SetupError
from clark.device import audio_io, checks, link, liveness, overlay, ui_session, vad
from clark.device.duck import Ducker
from clark.device.stopkey import StopKey
from clark.device.toast import ICON, Toasts
from clark.device.voice import DeviceVoice, FrameVad
from clark.protocol.contracts import TalkWanted
from clark.protocol.device import PRE_LISTEN_MS
from clark.screen import capture, control, notice
from clark.screen.desktop import WindowsDesktop
from clark.screen.win32 import APP_ID

log = logging.getLogger("clark.device")

KEY_CHECK_SECONDS = 20


def stored_config() -> dict:
    try:
        return link.load_config() or {}
    except (ValueError, KeyError) as e:  # a device.json with a refused or missing url: signed in afresh
        print(f"Ignoring the stored settings: {e}", file=sys.stderr)
        return {}


def sign_in(url: str, key: str | None, email: str, password: str, totp: str) -> hosted.Session:
    """Signs this computer in as a device and stores its session and settings (the setup screens and `signin`).
    Raises ValueError for a refused URL or a missing key, hosted.HostedError for a refused sign-in."""
    config = stored_config()
    hosted_url = config.get("hosted_url", hosted.HOSTED_URL)
    link.check_urls(url, hosted_url)  # the password and the tokens go only over https:// and wss://
    key = key or config.get("publishable_key")
    if not key:
        raise ValueError("the publishable key of the hosted sign-in project is needed")
    session = hosted.sign_in(hosted_url, key, email, password, totp)
    # The address first, under the refreshes' lock: whoever reads the new session finds its Main PC, not the one before.
    with link.session_lock():
        link.save_config(
            {
                "url": url,
                "device_id": config.get("device_id") or str(uuid.uuid4()),  # kept for life
                "name": socket.gethostname(),
                "hosted_url": hosted_url,
                "publishable_key": key,
            }
        )
        link.save_session(session)
    # The toasts' AppUserModelID, with an activator so clicks reach the running app (HKCU, no Start menu shortcut).
    register_hkey(APP_ID, "Clark", iconPath=ICON if ICON.is_file() else None, activator=True)
    return session


def signin(url: str) -> int:
    config = stored_config()
    try:  # before anything is typed
        link.check_urls(url, config.get("hosted_url", hosted.HOSTED_URL))
    except ValueError as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 1
    key = config.get("publishable_key") or getpass.getpass("Publishable key of the hosted sign-in project: ")
    email = input("Owner email: ")
    password = getpass.getpass("Password: ")
    totp = getpass.getpass("TOTP code: ")
    try:
        sign_in(url, key, email, password, totp)
    except (ValueError, hosted.HostedError) as e:
        why = e.reason if isinstance(e, hosted.HostedError) else str(e)
        print(f"Sign-in refused: {printable(why, newlines=False)}", file=sys.stderr)
        return 1
    print(f"Signed in. Device settings: {link.config_path()}; the session is in keyring clark.core/{link.SESSION_KEY}.")
    return 0


def start_stop_key(
    device: link.Device, loop: asyncio.AbstractEventLoop, ask: Callable[[BaseModel], bool]
) -> StopKey | None:
    """The always-on Ctrl+Copilot stop, and the Copilot key held (D-DZ): its press opens the microphone at once
    (`DeviceVoice.pre_listen`), at 400 ms it sends `TalkWanted` (`ask`) as the phone's side key does, and a tap closes
    the microphone again. Each runs on the loop. Best effort: a hook that cannot be installed is logged and the app runs
    on without it (the phone and the Clark app still set the stop)."""

    def on_loop(call: Callable[[DeviceVoice], object]) -> Callable[[], object]:
        return lambda: loop.call_soon_threadsafe(lambda: device.voice and call(device.voice))

    def wanted(voice: DeviceVoice) -> None:
        if not ask(TalkWanted()):
            voice.drop_pre_listen("not connected")

    key = StopKey(
        on_press=on_loop(lambda voice: voice.pre_listen()),
        on_hold=on_loop(wanted),
        on_tap=on_loop(lambda voice: voice.drop_pre_listen("tap")),
    )
    try:
        key.start(device.stop_callback(loop))
    except Exception:
        log.exception("Ctrl+Copilot stop key is not available on this computer")
        return None
    return key


def start_input_hooks(owner: notice.OwnerInput) -> liveness.InputHooks | None:
    """The owner-input hooks behind "in use". Best effort: without them `GetLastInputInfo` answers (it also counts
    Clark's own input, which only errs toward "in use")."""
    try:
        hooks = liveness.InputHooks(owner)
        hooks.start()
    except Exception:
        log.exception("input hooks are not available: in use falls back to GetLastInputInfo")
        return None
    return hooks


async def run() -> int:
    try:  # bad stored settings: device.json refused, or a keyring entry load_session cannot read (None)
        config = link.load_config()
        session = link.load_session()
    except (ValueError, KeyError) as e:
        log.error("%s", e)
        print(f"Refused: {e}. Sign in again: python -m clark.device signin", file=sys.stderr)
        return 1
    if not config or not session:
        log.error("not signed in")
        print("Not signed in. Run: python -m clark.device signin", file=sys.stderr)
        return 1
    capture.physical_pixels_process()  # before any window, capture or UI Automation work
    loop = asyncio.get_running_loop()

    def call_tap(message: BaseModel) -> bool:
        """Sends the owner's tap or key; a talk asked for that does not come is told."""
        sent, asked = device.send_voice(message), time.time() * 1000
        if not sent:
            log.warning("%s not sent: device-link is not connected", type(message).__name__)
        if isinstance(message, TalkWanted):
            if not sent:
                toasts.note("Not connected to Clark. No talk was started.")
            else:
                loop.call_later(PRE_LISTEN_MS / 1000, came, asked)
        return sent

    def came(asked: float) -> None:
        if device.voice and device.voice.talk is None and device.voice.opened < asked:
            toasts.note("Clark's voice did not answer. No talk was started.")

    toasts = Toasts(on_click=lambda tap: cards.tap(tap), post=loop.call_soon_threadsafe, on_voice=call_tap)
    # `cards` gives the toasts their state, and the Windows UI app everything it draws while it runs (`overlay.py`)
    cards = overlay.Overlay(
        toasts, click=lambda click: device.send(click), voice=call_tap, voice_of=lambda: device.voice
    )
    notice.card = overlay.control_notice
    device = link.Device(config, session, on_notify=cards.apply)
    device.on_linked = cards.linked
    try:  # its UI Automation objects live on the screen thread; without it this computer is never controlled
        device.desktop = await control.on_screen(WindowsDesktop)
    except Exception:
        log.exception("UI Automation is not available: no Computer Use on this computer")

    def changed(fields: dict) -> None:
        loop.call_soon_threadsafe(device.update, fields)

    notice.start_watcher(changed)
    hooks = start_input_hooks(device.owner)
    # Ctrl+Copilot and the Copilot key held, always on; during a hold the hold's own hook sees the chord (hold.py) and
    # serve_control sends it. Its callbacks reach device.voice on the loop, which runs them after it is set below.
    stop_key = start_stop_key(device, loop, call_tap)
    post = loop.call_soon_threadsafe
    ducker = Ducker()
    ducker.restore_saved()  # other apps' volume left low by a crash during a conversation
    device.voice = DeviceVoice(
        device.send_voice,
        lambda: device.current.get("earphones") is True,
        mic=audio_io.Mic(post),
        player=audio_io.Player(post),
        vad=FrameVad(),
        ducker=ducker,
    )
    device.voice.on_call = cards.on_call
    device.voice.on_change = cards.sync
    device.voice.on_level = cards.level
    log.info("device started: %s", config["url"])
    try:
        await asyncio.gather(device.run(), device.voice.refresh(), liveness.watch(changed, device.owner), cards.run())
    finally:
        if hooks:
            hooks.stop()
        if stop_key:
            stop_key.stop()
    return 0


def key_check(seconds: float = KEY_CHECK_SECONDS) -> int:
    """The owner's check of how the Copilot key arrives: every physical key event for `seconds`, as `vk=0x.. down=..
    flags=0x..` and the hook's decision, plus a line for a hold and for a stop (no characters are logged; the lines
    are not kept). The hook acts as in the app (a press is swallowed, its LWin up masked), but nothing is sent."""
    events: queue.SimpleQueue[str] = queue.SimpleQueue()
    key = StopKey(
        on_event=lambda vk, down, flags, decision: events.put(
            f"vk=0x{vk:02X} down={down} flags=0x{flags:02X} {decision.value}"
        ),
        on_hold=lambda: events.put("hold: a voice conversation would open"),
    )
    key.start(lambda: events.put("stop: the emergency stop would be set"))
    end = time.monotonic() + seconds
    try:
        while (left := end - time.monotonic()) > 0:
            try:
                line = events.get(timeout=left)
            except queue.Empty:
                break
            print(line, flush=True)
    finally:
        key.stop()
    return 0


def models() -> int:
    """The voice model this computer runs: Silero VAD for conversations (its pinned revision and SHA-256)."""
    try:
        vad.fetch_model()
    except SetupError as e:
        print(f"Failed: {e}", file=sys.stderr)
        return 1
    print(f"Voice models are in {vad.MODELS_DIR}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m clark.device")
    commands = parser.add_subparsers(dest="command")
    sign = commands.add_parser("signin", help="sign this computer in with the owner's hosted account")
    sign.add_argument("--url", help="device-link's address (default: through the tunnel, wss://<api_host>/devices)")
    commands.add_parser("models", help="fetch the voice model this computer runs")
    commands.add_parser("key-check", help="print every physical key event and the Copilot key's decisions for 20 s")
    commands.add_parser("system-check", help="speak a sentence with Windows speech while listening: what is heard?")
    commands.add_parser(
        "ui-token", help="print a fresh access token of this computer's session for the Windows UI app, as JSON"
    )
    args = parser.parse_args(argv)
    if args.command == "signin":
        return signin(args.url or f"wss://{api_host()}/devices")  # the Main Computer uses 127.0.0.1:56330
    if args.command == "models":
        return models()
    if args.command == "key-check":
        return key_check()
    if args.command == "system-check":
        return checks.system_check()
    if args.command == "ui-token":
        return ui_session.token()
    start_logging("device")
    return asyncio.run(run())  # start_logging logs what ends it, without the exception's text


if __name__ == "__main__":
    sys.exit(main())
