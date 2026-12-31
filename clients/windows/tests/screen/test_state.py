"""The window procedure's decoding of Windows' messages, and the state thread surviving a Core Audio failure. Lock
and screen changes themselves are checked by the owner (the Claude desktop container gets no such notification)."""

import contextlib
import ctypes
import queue
from _ctypes import COMError

from clark.screen import state


def display(value: int, guid=state.GUID_CONSOLE_DISPLAY_STATE, length: int = 4) -> state.POWERBROADCAST_SETTING:
    return state.POWERBROADCAST_SETTING(guid, length, (ctypes.c_ubyte * 4)(value))


def test_window_messages_become_state():
    seen, lock = [], [True]
    watcher = state.Watcher(seen.append, locked=lambda: lock[0])
    watcher.handle(state.WM_WTSSESSION_CHANGE, state.WTS_SESSION_LOCK, 0)
    lock[0] = False
    watcher.handle(state.WM_WTSSESSION_CHANGE, state.WTS_SESSION_LOCK, 0)  # wparam is not trusted: the query is
    watcher.handle(state.WM_WTSSESSION_CHANGE, 0x5, 0)  # logon: not a lock change
    settings = [display(0), display(1), display(2)]  # off, on, dimmed
    for setting in settings:
        watcher.handle(state.WM_POWERBROADCAST, state.PBT_POWERSETTINGCHANGE, ctypes.addressof(setting))
    watcher.handle(state.WM_AUDIO, 0, 0)  # no Core Audio registered: earphones unknown, left out
    assert seen == [{"locked": True}, {"locked": False}, {"screen_on": False}, {"screen_on": True}, {"screen_on": True}]


def test_lock_flags():
    # -1: WTS_SESSIONSTATE_UNKNOWN
    assert [state.lock_from_flags(f) for f in (0, 1, -1, 7)] == [
        True,
        False,
        None,
        None,
    ]


def test_core_audio_failure_leaves_lock_and_screen_working(monkeypatch):
    """The real hidden window on its thread (no notification is waited for): a Core Audio registration error is
    logged, earphones stay unknown, and the lock query and the display state still arrive."""

    def broken(self, changed):
        raise COMError(-2147221008, "CoInitialize has not been called", None)

    monkeypatch.setattr(state.Watcher, "_watch_audio", broken)
    seen = queue.Queue()
    state.Watcher(seen.put, locked=lambda: False).start()
    fields = {}
    while not {"locked", "screen_on"} <= fields.keys():
        fields.update(seen.get(timeout=10))
    with contextlib.suppress(queue.Empty):
        while True:  # whatever else the thread reports meanwhile (its first earphones read comes after the screen)
            fields.update(seen.get(timeout=1))
    assert "earphones" not in fields


def test_forged_messages_are_ignored():
    seen = []
    watcher = state.Watcher(seen.append, locked=lambda: None)
    watcher.handle(state.WM_WTSSESSION_CHANGE, state.WTS_SESSION_UNLOCK, 0)  # query failed: unknown, not unlocked
    for setting in (display(0, guid=state.GUID(1)), display(0, length=1)):  # another setting; a wrong length
        watcher.handle(state.WM_POWERBROADCAST, state.PBT_POWERSETTINGCHANGE, ctypes.addressof(setting))
    for address in (0, 1, 0x10):  # unreadable lParams fail without a crash
        watcher.handle(state.WM_POWERBROADCAST, state.PBT_POWERSETTINGCHANGE, address)
    assert seen == [] and watcher.lock_unknown


def test_property_change_filters_form_factor():
    from clark.screen import audio

    seen = []
    client = audio.Client(lambda: seen.append(1))
    form = audio.PROPERTYKEY(audio.PKEY_AudioEndpoint_FormFactor.fmtid, 0)
    other = audio.PROPERTYKEY(audio.GUID("{9855C4CD-DF8C-449C-A181-8191B68BD06C}"), 0)  # PKEY_AudioEndpoint_GUID
    client.OnPropertyValueChanged("id", ctypes.addressof(other))
    assert seen == []
    client.OnPropertyValueChanged("id", ctypes.addressof(form))
    assert seen == [1]
