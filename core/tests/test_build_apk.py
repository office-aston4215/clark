import importlib.util
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location("build_apk", Path(__file__).parents[2] / "scripts" / "build_apk.py")


def load():
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    return module


build_apk = load()

PHONE, WATCH = "R3CX0", "adb-RFAT0 (2)._adb-tls-connect._tcp"
HEADER = "* daemon started successfully\nList of devices attached\n"


def test_the_only_device_needs_no_name():
    assert build_apk.target(f"{HEADER}{PHONE}\tdevice\n\n", ["--install"]) == PHONE


def test_with_several_devices_only_a_named_one_is_installed_on():
    listed = f"{HEADER}{PHONE}\tdevice\n{WATCH}\toffline\n"  # one that is offline now still counts
    with pytest.raises(SystemExit) as stop:
        build_apk.target(listed, ["--install", "--watch"])
    assert PHONE in str(stop.value) and WATCH in str(stop.value)
    assert build_apk.target(listed, ["--install", "--serial", WATCH]) == WATCH


@pytest.mark.parametrize("args", [["--serial", "other"], ["--serial"], ["--serial", "--watch"]])
def test_a_name_that_is_not_connected_stops_even_with_one_device(args):
    with pytest.raises(SystemExit):
        build_apk.target(f"{HEADER}{PHONE}\tdevice\n", ["--install", *args])


def test_no_device_stops():
    with pytest.raises(SystemExit):
        build_apk.target(HEADER, ["--install"])


APP = "com.aston4215.clark"
CONTROL = f"{APP}/{APP}.control.ControlService"
LIST = "enabled_accessibility_services"


class Watch:
    """The watch behind a faked `subprocess.run`: its shell parses the joined arguments again, as adb's does."""

    def __init__(self, services="null", fails=(), ignores=()):
        self.settings = {LIST: services}
        self.fails, self.ignores = fails, ignores  # beginnings of commands: no connection; exit code 0 without effect
        self.granted, self.appops, self.idle, self.roles, self.ran = [], [], [], [], []

    def run(self, argv, **kwargs):
        assert argv[:4] == ["adb", "-s", WATCH, "shell"]
        assert (kwargs["encoding"], kwargs["errors"]) == ("utf-8", "replace")  # not the Windows code page
        line = re.sub(r"('[^']*')|\$\w+", lambda m: m[1] or "", " ".join(argv[4:]))
        command = " ".join(shlex.split(line))
        self.ran.append(command)
        if command.startswith(tuple(self.fails)):
            return SimpleNamespace(returncode=1, stdout="")
        return SimpleNamespace(
            returncode=0, stdout="" if command.startswith(tuple(self.ignores)) else self.do(command.split())
        )

    def do(self, words):
        match words:
            case ["pm", "grant", _, name]:
                self.granted.append(name)
            case ["dumpsys", "package", _]:
                return "".join(f"      {name}: granted=true, flags=[ USER_SET]\n" for name in self.granted)
            case ["appops", "set", _, op, "allow"]:
                self.appops.append(op)
            case ["appops", "get", _, op]:
                return f"{op}: {'allow' if op in self.appops else 'default'}\n"
            case ["dumpsys", "deviceidle", "whitelist"]:
                return "".join(f"user,{name},10123\n" for name in self.idle)
            case ["dumpsys", "deviceidle", "whitelist", name]:
                self.idle.append(name[1:])
            case ["cmd", "notification", "allow_listener", name]:
                self.settings["enabled_notification_listeners"] = name
            case ["cmd", "notification", "allow_dnd", name]:
                self.settings["enabled_notification_policy_access_packages"] = name
            case ["cmd", "role", "add-role-holder", _, name]:
                self.roles.append(name)
            case ["cmd", "role", "get-role-holders", _]:
                return "\n".join(self.roles)
            case ["settings", "get", _, name]:
                return self.settings.get(name, "null") + "\n"
            case ["settings", "put", _, name, value]:
                self.settings[name] = value
            case _:
                raise AssertionError(words)
        return ""


def set_up(monkeypatch, watch):
    monkeypatch.setattr(build_apk.subprocess, "run", watch.run)
    monkeypatch.setattr(build_apk.time, "sleep", lambda _: None)
    return build_apk.watch_setup(["adb", "-s", WATCH])


@pytest.mark.parametrize(
    ("old", "new"),
    [("null", {CONTROL}), ("a/a.O$S:b/.B", {"a/a.O$S", "b/.B", CONTROL}), (f"b/.B:{CONTROL}", {"b/.B", CONTROL})],
)
def test_the_watch_setup_keeps_the_other_accessibility_services(monkeypatch, capsys, old, new):
    watch = Watch(old)
    assert set_up(monkeypatch, watch) == []
    assert set(watch.settings[LIST].split(":")) == new
    assert "Set up the watch." in capsys.readouterr().out


def test_an_accessibility_list_that_cannot_be_read_is_not_written(monkeypatch, capsys):
    watch = Watch("a/.B", fails=[f"settings get secure {LIST}"])
    assert set_up(monkeypatch, watch) == ["accessibility service"]
    assert watch.settings[LIST] == "a/.B"
    out = capsys.readouterr().out
    assert "accessibility service" in out and "Set up the watch." not in out


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("pm grant com.aston4215.clark android.permission.health.READ_HEART_RATE", "health.READ_HEART_RATE"),
        ("appops set", "display over other apps"),
        ("dumpsys deviceidle whitelist +", "battery exemption"),
        ("cmd notification allow_listener", "notification access"),
        ("cmd notification allow_dnd", "Do Not Disturb access"),
        ("cmd role add-role-holder", "Clark as the assistant"),
        (f"settings put secure {LIST}", "accessibility service"),
        ("settings put secure accessibility_enabled", "accessibility service"),
        ("settings put global", "Knock knock"),
    ],
)
def test_a_step_that_did_not_take_is_named(monkeypatch, command, name):
    assert set_up(monkeypatch, Watch(fails=[command])) == [name]
    assert set_up(monkeypatch, Watch(ignores=[command])) == [name]


@pytest.mark.parametrize(
    ("args", "form", "missing"), [([], "phone", None), (["--watch"], "wear", []), (["--watch"], "wear", ["x"])]
)
def test_main_builds_and_installs_the_form_asked_for(monkeypatch, args, form, missing):
    monkeypatch.setattr(sys, "argv", ["build_apk.py", "--install", *args])
    module, ran, set_up_on, copied = load(), [], [], []

    def run(argv, **kwargs):
        ran.append([str(arg) for arg in argv])
        if argv[-1] == "devices":
            assert (kwargs["encoding"], kwargs["errors"]) == ("utf-8", "replace")
        return SimpleNamespace(returncode=0, stdout=f"{HEADER}{WATCH}\tdevice\n" if argv[-1] == "devices" else "7\n")

    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setattr(module.shutil, "which", lambda _: "adb")
    monkeypatch.setattr(module, "release_key", lambda: "test")
    monkeypatch.setattr(module.shutil, "copyfile", lambda *paths: copied.append(paths))
    monkeypatch.setattr(module, "watch_setup", lambda adb: set_up_on.append(adb) or missing)
    assert module.main() == (1 if missing else 0)
    assert f":app:assemble{form.capitalize()}Release" in next(argv for argv in ran if "gradlew" in argv[0])
    (install,) = [argv for argv in ran if "install" in argv]
    assert install[:3] == ["adb", "-s", WATCH] and install[-1] == str(module.OUT)
    assert copied == [(module.APK, module.OUT)] and module.APK.name == f"app-{form}-release.apk"
    assert module.OUT.parent == module.ROOT
    assert re.fullmatch(rf"Clark-{'Watch' if args else 'Phone'}-\d+\.\d+\.\d+\.apk", module.OUT.name)
    assert set_up_on == ([["adb", "-s", WATCH]] if form == "wear" else [])
    assert ran[-1][:4] == ["adb", "-s", WATCH, "shell"]  # it opens the app, also after a step that failed
