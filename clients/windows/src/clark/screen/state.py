"""This Windows computer's state for device-link: lock, screen and earphones (`at_home` stays null on Windows).

A hidden window on its own thread receives the session notifications (lock, unlock) and the console display state;
Core Audio's endpoint callbacks are posted to the same window, which then reads the default render endpoint's form
factor again. `on_change(fields)` is called on that thread with the fields that changed; the caller moves it to its
event loop. Constants and structures are from the Windows SDK headers (WtsApi32.h, WinUser.h, winnt.h,
mmdeviceapi.h, propsys.h).
"""

import ctypes
import logging
import threading
from _ctypes import COMError
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

from clark.screen import win32
from clark.screen.win32 import WNDCLASSW, WNDPROC

log = logging.getLogger("clark.device")

WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x7, 0x8
WM_POWERBROADCAST = 0x0218
PBT_POWERSETTINGCHANGE = 0x8013
WM_AUDIO = 0x8000 + 1  # WM_APP + 1: the default audio endpoint may have changed
NOTIFY_FOR_THIS_SESSION = 0
DEVICE_NOTIFY_WINDOW_HANDLE = 0
WTS_CURRENT_SESSION = 0xFFFFFFFF
WTS_SESSION_INFO_EX = 25  # WTS_INFO_CLASS.WTSSessionInfoEx
WTS_SESSIONSTATE_LOCK, WTS_SESSIONSTATE_UNLOCK = 0, 1
HEADPHONES, HEADSET = 3, 5  # EndpointFormFactor


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


GUID_CONSOLE_DISPLAY_STATE = GUID(
    0x6FE69556, 0x704A, 0x47A0, (ctypes.c_ubyte * 8)(0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47)
)


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [("PowerSetting", GUID), ("DataLength", wintypes.DWORD), ("Data", ctypes.c_ubyte * 4)]


class WTSINFOEX_LEVEL1_W(ctypes.Structure):
    _fields_ = [
        ("SessionId", wintypes.ULONG),
        ("SessionState", ctypes.c_int),
        ("SessionFlags", wintypes.LONG),
        ("WinStationName", wintypes.WCHAR * 33),
        ("UserName", wintypes.WCHAR * 21),
        ("DomainName", wintypes.WCHAR * 18),
        ("LogonTime", wintypes.LARGE_INTEGER),
        ("ConnectTime", wintypes.LARGE_INTEGER),
        ("DisconnectTime", wintypes.LARGE_INTEGER),
        ("LastInputTime", wintypes.LARGE_INTEGER),
        ("CurrentTime", wintypes.LARGE_INTEGER),
        ("IncomingBytes", wintypes.DWORD),
        ("OutgoingBytes", wintypes.DWORD),
        ("IncomingFrames", wintypes.DWORD),
        ("OutgoingFrames", wintypes.DWORD),
        ("IncomingCompressedBytes", wintypes.DWORD),
        ("OutgoingCompressedBytes", wintypes.DWORD),
    ]


class WTSINFOEXW(ctypes.Structure):
    _fields_ = [("Level", wintypes.DWORD), ("Data", WTSINFOEX_LEVEL1_W)]  # the union has this one member


wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
wtsapi32.WTSQuerySessionInformationW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
]
wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]


def session_locked() -> bool | None:
    """This session's lock state from WTSQuerySessionInformationW; None when the query fails (unknown)."""
    buffer, size = ctypes.c_void_p(), wintypes.DWORD()
    if not wtsapi32.WTSQuerySessionInformationW(
        None, WTS_CURRENT_SESSION, WTS_SESSION_INFO_EX, ctypes.byref(buffer), ctypes.byref(size)
    ):
        return None
    try:
        assert buffer.value is not None  # the call succeeded
        return lock_from_flags(WTSINFOEXW.from_address(buffer.value).Data.SessionFlags)
    finally:
        wtsapi32.WTSFreeMemory(buffer)


def lock_from_flags(flags: int) -> bool | None:
    """WTSINFOEX SessionFlags: 0 locked, 1 unlocked; anything else (WTS_SESSIONSTATE_UNKNOWN, -1) is unknown."""
    return {WTS_SESSIONSTATE_LOCK: True, WTS_SESSIONSTATE_UNLOCK: False}.get(flags)


def _copy_setting(address: int) -> POWERBROADCAST_SETTING | None:
    """The POWERBROADCAST_SETTING at `address`, copied; None when that memory cannot be read (a forged lParam)."""
    setting, read = POWERBROADCAST_SETTING(), ctypes.c_size_t()
    kernel32 = win32.kernel32()
    ok = kernel32.ReadProcessMemory(
        kernel32.GetCurrentProcess(), address, ctypes.byref(setting), ctypes.sizeof(setting), ctypes.byref(read)
    )
    return setting if ok and read.value == ctypes.sizeof(setting) else None


class Watcher:
    """`start()` runs the window on a daemon thread. `handle` is the window procedure's decoding. `locked` is the
    lock query (replaceable in tests)."""

    def __init__(self, on_change: Callable[[dict], None], locked: Callable[[], bool | None] = session_locked):
        self.on_change = on_change
        self.locked = locked
        self.lock_unknown = False  # the last lock query failed: logged once per run of failures
        self.hwnd = None
        self.audio: tuple[Any, Any] | None = None  # (enumerator, callback): kept referenced while registered

    def start(self) -> None:
        threading.Thread(target=self._run, name="device-state", daemon=True).start()

    def handle(self, msg: int, wparam: int, lparam: int) -> None:
        """Any process on this desktop can post this window a message, so none is trusted as it comes: a session
        change only prompts the lock query, and a power setting is copied with ReadProcessMemory (an unreadable
        lParam fails instead of crashing) and used only when it is the console display state with 4 data bytes."""
        if msg == WM_WTSSESSION_CHANGE and wparam in (WTS_SESSION_LOCK, WTS_SESSION_UNLOCK):
            self._lock_changed()
        elif msg == WM_POWERBROADCAST and wparam == PBT_POWERSETTINGCHANGE:
            setting = _copy_setting(lparam)
            if setting and bytes(setting.PowerSetting) == bytes(GUID_CONSOLE_DISPLAY_STATE) and setting.DataLength == 4:
                # 0 off, 1 on, 2 dimmed: a dimmed screen is still on
                self.on_change({"screen_on": int.from_bytes(bytes(setting.Data), "little") != 0})
        elif msg == WM_AUDIO and self.audio is not None:  # without Core Audio, earphones stay unknown (omitted)
            self.on_change({"earphones": self._earphones()})

    def _lock_changed(self) -> None:
        """An unknown lock state (the query failed) is left out of the state, never reported as unlocked."""
        locked = self.locked()
        if locked is None:
            if not self.lock_unknown:
                log.error("lock state unknown: WTSQuerySessionInformationW failed (%s)", ctypes.get_last_error())
            self.lock_unknown = True
            return
        self.lock_unknown = False
        self.on_change({"locked": locked})

    def _run(self) -> None:
        try:
            self._window()
        except Exception:  # under pythonw a thread's traceback goes nowhere: into device.log instead
            log.exception("device state stopped: lock, screen and earphones are no longer reported")

    def _window(self) -> None:
        user32 = win32.user32()

        def proc(hwnd, msg, wparam, lparam):
            try:
                self.handle(msg, wparam, lparam)
            except Exception:  # a failed read must not end the message loop; ctypes would print it to no stderr
                log.exception("device state message %#x failed", msg)
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = WNDPROC(proc)  # referenced for the window's life
        hinstance = win32.kernel32().GetModuleHandleW(None)
        cls = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinstance, lpszClassName="ClarkDeviceState")
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        # A top-level window that is never shown: session and power notifications are sent to it directly. Not a
        # message-only window: Microsoft's pages for the two registrations do not say they work with one.
        self.hwnd = user32.CreateWindowExW(
            0, cls.lpszClassName, "Clark device", 0, 0, 0, 0, 0, None, None, hinstance, None
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._lock_changed()  # no notification until it next changes
        if not wtsapi32.WTSRegisterSessionNotification(self.hwnd, NOTIFY_FOR_THIS_SESSION):
            log.error("lock state: WTSRegisterSessionNotification failed (%s)", ctypes.get_last_error())
        # Windows sends the current display state right after this registration.
        if not user32.RegisterPowerSettingNotification(
            self.hwnd, ctypes.byref(GUID_CONSOLE_DISPLAY_STATE), DEVICE_NOTIFY_WINDOW_HANDLE
        ):
            log.error("screen state: RegisterPowerSettingNotification failed (%s)", ctypes.get_last_error())
        try:
            self._watch_audio(lambda: user32.PostMessageW(self.hwnd, WM_AUDIO, 0, 0))
        except (OSError, COMError):  # earphones stay unknown; lock and screen go on
            log.exception("earphones: Core Audio is not available")
        user32.PostMessageW(self.hwnd, WM_AUDIO, 0, 0)  # the first read
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _watch_audio(self, changed: Callable[[], None]) -> None:
        import comtypes

        from clark.screen import audio

        # Explicitly, not by import order: comtypes initializes COM only on the thread that first imports it. This
        # thread pumps messages, so STA; a second call on the same thread returns S_FALSE, which is success.
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        enumerator = comtypes.CoCreateInstance(
            audio.CLSID_MMDeviceEnumerator, audio.IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )
        callback = audio.Client(changed)
        enumerator.RegisterEndpointNotificationCallback(callback)  # pyright: ignore[reportAttributeAccessIssue] - COM methods are made at run time
        self.audio = (enumerator, callback)

    def _earphones(self) -> bool:
        from clark.screen import audio

        assert self.audio is not None  # only asked once the watcher registered
        return audio.default_form_factor(self.audio[0]) in (HEADPHONES, HEADSET)
