"""Core Audio through comtypes: the default render endpoint's form factor and its change callbacks.

Imported only on the state thread, which initializes COM for itself (`Watcher._watch_audio`).
Interfaces as declared in the Windows SDK's mmdeviceapi.h and propsys.h (vtable order matters).
"""

import ctypes
import logging
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown  # pyright: ignore[reportPrivateImportUsage] - comtypes re-exports them

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
STGM_READ = 0
VT_UI4 = 19


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


PKEY_AudioEndpoint_FormFactor = PROPERTYKEY(GUID("{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E}"), 0)


class PROPVARIANT(ctypes.Structure):
    """Only the VT_UI4 member is read; the union is sized for the largest member (16 bytes on x64)."""

    _fields_ = [
        ("vt", wintypes.USHORT),
        ("reserved", wintypes.USHORT * 3),
        ("ulVal", wintypes.ULONG),
        ("padding", ctypes.c_ubyte * 12),
    ]


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD([], HRESULT, "GetCount", (["out"], ctypes.POINTER(wintypes.DWORD), "cProps")),
        COMMETHOD(
            [], HRESULT, "GetAt", (["in"], wintypes.DWORD, "iProp"), (["out"], ctypes.POINTER(PROPERTYKEY), "pkey")
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetValue",
            (["in"], ctypes.POINTER(PROPERTYKEY), "key"),
            (["out"], ctypes.POINTER(PROPVARIANT), "pv"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetValue",
            (["in"], ctypes.POINTER(PROPERTYKEY), "key"),
            (["in"], ctypes.POINTER(PROPVARIANT), "propvar"),
        ),
        COMMETHOD([], HRESULT, "Commit"),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "Activate",
            (["in"], ctypes.POINTER(GUID), "iid"),
            (["in"], wintypes.DWORD, "dwClsCtx"),
            (["in"], ctypes.c_void_p, "pActivationParams"),
            (["out"], ctypes.POINTER(ctypes.c_void_p), "ppInterface"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "OpenPropertyStore",
            (["in"], wintypes.DWORD, "stgmAccess"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IPropertyStore)), "ppProperties"),
        ),
        COMMETHOD([], HRESULT, "GetId", (["out"], ctypes.POINTER(wintypes.LPWSTR), "ppstrId")),
        COMMETHOD([], HRESULT, "GetState", (["out"], ctypes.POINTER(wintypes.DWORD), "pdwState")),
    ]


class IMMNotificationClient(IUnknown):
    _iid_ = GUID("{7991EEC9-7E89-4D85-8390-6C703CEC60C0}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "OnDeviceStateChanged",
            (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
            (["in"], wintypes.DWORD, "dwNewState"),
        ),
        COMMETHOD([], HRESULT, "OnDeviceAdded", (["in"], wintypes.LPCWSTR, "pwstrDeviceId")),
        COMMETHOD([], HRESULT, "OnDeviceRemoved", (["in"], wintypes.LPCWSTR, "pwstrDeviceId")),
        COMMETHOD(
            [],
            HRESULT,
            "OnDefaultDeviceChanged",
            (["in"], ctypes.c_int, "flow"),
            (["in"], ctypes.c_int, "role"),
            (["in"], wintypes.LPCWSTR, "pwstrDefaultDeviceId"),
        ),
        # PROPERTYKEY by value: the x64 ABI passes a 20-byte struct as a pointer to a copy
        COMMETHOD(
            [],
            HRESULT,
            "OnPropertyValueChanged",
            (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
            (["in"], ctypes.c_void_p, "key"),
        ),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "EnumAudioEndpoints",
            (["in"], ctypes.c_int, "dataFlow"),
            (["in"], wintypes.DWORD, "dwStateMask"),
            (["out"], ctypes.POINTER(ctypes.c_void_p), "ppDevices"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDefaultAudioEndpoint",
            (["in"], ctypes.c_int, "dataFlow"),
            (["in"], ctypes.c_int, "role"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "ppEndpoint"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDevice",
            (["in"], wintypes.LPCWSTR, "pwstrId"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "ppDevice"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "RegisterEndpointNotificationCallback",
            (["in"], ctypes.POINTER(IMMNotificationClient), "pClient"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "UnregisterEndpointNotificationCallback",
            (["in"], ctypes.POINTER(IMMNotificationClient), "pClient"),
        ),
    ]


class Client(comtypes.COMObject):
    """Every endpoint event only asks for a fresh read (on the state thread, not on Core Audio's own thread)."""

    _com_interfaces_ = [IMMNotificationClient]  # noqa: RUF012 - comtypes reads the class attribute

    def __init__(self, changed: Callable[[], None]):
        super().__init__()
        self.changed = changed

    def OnDeviceStateChanged(self, device_id, state):
        self.changed()

    def OnDeviceAdded(self, device_id):
        self.changed()

    def OnDeviceRemoved(self, device_id):
        self.changed()

    def OnDefaultDeviceChanged(self, flow, role, device_id):
        self.changed()

    def OnPropertyValueChanged(self, device_id, key):
        # a jack's form factor can change on the same endpoint; other properties (volume, name) are no news
        changed = PROPERTYKEY.from_address(key)
        if changed.fmtid == PKEY_AudioEndpoint_FormFactor.fmtid and changed.pid == PKEY_AudioEndpoint_FormFactor.pid:
            self.changed()


E_NOTFOUND = -2147023728  # HRESULT_FROM_WIN32(ERROR_NOT_FOUND): no default render endpoint


def default_form_factor(enumerator) -> int | None:
    """The default console render endpoint's EndpointFormFactor; None when there is no such endpoint."""
    try:
        device = enumerator.GetDefaultAudioEndpoint(0, 0)  # eRender, eConsole
    except comtypes.COMError as e:  # pyright: ignore[reportPrivateImportUsage] - comtypes re-exports it
        if e.hresult == E_NOTFOUND:
            return None
        raise
    value = device.OpenPropertyStore(STGM_READ).GetValue(ctypes.byref(PKEY_AudioEndpoint_FormFactor))
    return value.ulVal if value.vt == VT_UI4 else None


# --- audio sessions (audiopolicy.h, audioclient.h): the volume of other apps' sessions, for ducking (duck.py)

CLSCTX_ALL = 23


class ISimpleAudioVolume(IUnknown):
    _iid_ = GUID("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "SetMasterVolume",
            (["in"], ctypes.c_float, "fLevel"),
            (["in"], ctypes.POINTER(GUID), "EventContext"),
        ),
        COMMETHOD([], HRESULT, "GetMasterVolume", (["out"], ctypes.POINTER(ctypes.c_float), "pfLevel")),
        COMMETHOD(
            [], HRESULT, "SetMute", (["in"], wintypes.BOOL, "bMute"), (["in"], ctypes.POINTER(GUID), "EventContext")
        ),
        COMMETHOD([], HRESULT, "GetMute", (["out"], ctypes.POINTER(wintypes.BOOL), "pbMute")),
    ]


class IAudioSessionControl(IUnknown):
    _iid_ = GUID("{F4B1A599-7266-4319-A8CA-E70ACB11E8CD}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD([], HRESULT, "GetState", (["out"], ctypes.POINTER(ctypes.c_int), "pRetVal")),
        COMMETHOD([], HRESULT, "GetDisplayName", (["out"], ctypes.POINTER(wintypes.LPWSTR), "pRetVal")),
        COMMETHOD(
            [],
            HRESULT,
            "SetDisplayName",
            (["in"], wintypes.LPCWSTR, "Value"),
            (["in"], ctypes.POINTER(GUID), "EventContext"),
        ),
        COMMETHOD([], HRESULT, "GetIconPath", (["out"], ctypes.POINTER(wintypes.LPWSTR), "pRetVal")),
        COMMETHOD(
            [],
            HRESULT,
            "SetIconPath",
            (["in"], wintypes.LPCWSTR, "Value"),
            (["in"], ctypes.POINTER(GUID), "EventContext"),
        ),
        COMMETHOD([], HRESULT, "GetGroupingParam", (["out"], ctypes.POINTER(GUID), "pRetVal")),
        COMMETHOD(
            [],
            HRESULT,
            "SetGroupingParam",
            (["in"], ctypes.POINTER(GUID), "Override"),
            (["in"], ctypes.POINTER(GUID), "EventContext"),
        ),
        COMMETHOD([], HRESULT, "RegisterAudioSessionNotification", (["in"], ctypes.c_void_p, "NewNotifications")),
        COMMETHOD([], HRESULT, "UnregisterAudioSessionNotification", (["in"], ctypes.c_void_p, "NewNotifications")),
    ]


class IAudioSessionControl2(IAudioSessionControl):
    _iid_ = GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD([], HRESULT, "GetSessionIdentifier", (["out"], ctypes.POINTER(wintypes.LPWSTR), "pRetVal")),
        COMMETHOD([], HRESULT, "GetSessionInstanceIdentifier", (["out"], ctypes.POINTER(ctypes.c_void_p), "pRetVal")),
        COMMETHOD([], HRESULT, "GetProcessId", (["out"], ctypes.POINTER(wintypes.DWORD), "pRetVal")),
        COMMETHOD([], HRESULT, "IsSystemSoundsSession"),
        COMMETHOD([], HRESULT, "SetDuckingPreference", (["in"], wintypes.BOOL, "optOut")),
    ]


class IAudioSessionEnumerator(IUnknown):
    _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD([], HRESULT, "GetCount", (["out"], ctypes.POINTER(ctypes.c_int), "SessionCount")),
        COMMETHOD(
            [],
            HRESULT,
            "GetSession",
            (["in"], ctypes.c_int, "SessionCount"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IAudioSessionControl)), "Session"),
        ),
    ]


class IAudioSessionNotification(IUnknown):
    _iid_ = GUID("{641DD20B-4D41-49CC-ABA3-174B9477BB08}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD([], HRESULT, "OnSessionCreated", (["in"], ctypes.POINTER(IAudioSessionControl), "NewSession")),
    ]


class IAudioSessionManager(IUnknown):
    _iid_ = GUID("{BFA971F1-4D5E-40BB-935E-967039BFBEE4}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "GetAudioSessionControl",
            (["in"], ctypes.POINTER(GUID), "AudioSessionGuid"),
            (["in"], wintypes.DWORD, "StreamFlags"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IAudioSessionControl)), "SessionControl"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetSimpleAudioVolume",
            (["in"], ctypes.POINTER(GUID), "AudioSessionGuid"),
            (["in"], wintypes.DWORD, "StreamFlags"),
            (["out"], ctypes.POINTER(ctypes.POINTER(ISimpleAudioVolume)), "AudioVolume"),
        ),
    ]


class IAudioSessionManager2(IAudioSessionManager):
    _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
    _methods_ = [  # noqa: RUF012 - comtypes reads the class attribute
        COMMETHOD(
            [],
            HRESULT,
            "GetSessionEnumerator",
            (["out"], ctypes.POINTER(ctypes.POINTER(IAudioSessionEnumerator)), "SessionList"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "RegisterSessionNotification",
            (["in"], ctypes.POINTER(IAudioSessionNotification), "SessionNotification"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "UnregisterSessionNotification",
            (["in"], ctypes.POINTER(IAudioSessionNotification), "SessionNotification"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "RegisterDuckNotification",
            (["in"], wintypes.LPCWSTR, "sessionID"),
            (["in"], ctypes.c_void_p, "duckNotification"),
        ),
        COMMETHOD([], HRESULT, "UnregisterDuckNotification", (["in"], ctypes.c_void_p, "duckNotification")),
    ]


_CoTaskMemFree = ctypes.WinDLL("ole32").CoTaskMemFree
_CoTaskMemFree.argtypes = [ctypes.c_void_p]
_CoTaskMemFree.restype = None


class Session:
    """One audio session of the default render endpoint: its instance id, owning process and own volume."""

    def __init__(self, control):
        self.control = control.QueryInterface(IAudioSessionControl2)
        self.volume = control.QueryInterface(ISimpleAudioVolume)
        raw = self.control.GetSessionInstanceIdentifier()  # a CoTaskMem string we own: read, then free
        try:
            self.id: str = ctypes.wstring_at(raw)
        finally:
            _CoTaskMemFree(ctypes.c_void_p(raw))
        self.pid: int = self.control.GetProcessId()

    @property
    def level(self) -> float:
        return self.volume.GetMasterVolume()

    @level.setter
    def level(self, value: float) -> None:
        self.volume.SetMasterVolume(value, None)


class _Created(comtypes.COMObject):
    _com_interfaces_ = [IAudioSessionNotification]  # noqa: RUF012 - comtypes reads the class attribute

    def __init__(self, created: Callable[[Session], None]):
        super().__init__()
        self.created = created

    def OnSessionCreated(self, new_session):  # on a Core Audio thread
        try:
            self.created(Session(new_session))
        except Exception:
            logging.getLogger("clark.device").warning("a new audio session was unreadable", exc_info=True)
        return 0


class Sessions:
    """The default render endpoint's sessions, read afresh at each call (the default can change between talks).
    Made on the thread that uses it, which gets COM here (the same apartment mode comtypes picks at import; a second
    call on a thread that has it is harmless)."""

    def __init__(self):
        comtypes.CoInitializeEx()

    def _manager(self) -> Any:
        enumerator: Any = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )
        device = enumerator.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
        pointer = device.Activate(ctypes.byref(IAudioSessionManager2._iid_), CLSCTX_ALL, None)
        return ctypes.cast(pointer, ctypes.POINTER(IAudioSessionManager2))

    def list(self) -> list[Session]:
        sessions = self._manager().GetSessionEnumerator()
        found = []
        for i in range(sessions.GetCount()):
            try:
                found.append(Session(sessions.GetSession(i)))
            except comtypes.COMError:  # pyright: ignore[reportPrivateImportUsage]
                continue  # gone since the count
        return found

    def watch(self, created: Callable[[Session], None]) -> Callable[[], None]:
        """`created(session)` runs on a Core Audio thread for each new session; the result stops it."""
        manager, callback = self._manager(), _Created(created)
        manager.RegisterSessionNotification(callback)
        return lambda: manager.UnregisterSessionNotification(callback)
