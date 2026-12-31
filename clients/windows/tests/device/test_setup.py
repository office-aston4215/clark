"""`python -m clark.device.setup` as the app drives it on a device-only computer: JSON in, JSON lines out. Nothing is
registered and nobody is signed in: the script and the sign-in are fakes."""

import io
import json
import sys

import pytest

from clark.common import hosted
from clark.device import __main__ as device
from clark.device import setup, tasks


def lines(capsys) -> list[dict]:
    return [json.loads(x) for x in capsys.readouterr().out.splitlines()]


def feed(monkeypatch, value) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(value)))


ANSWERS = {"url": "wss://x.example/devices", "publishable_key": "pk", "email": "o", "password": "pw", "totp": "1"}


def test_signin_on_a_device_needs_no_core(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(device, "sign_in", lambda *a: seen.append(a) or hosted.Session("a", "r", 1, "owner-id"))
    feed(monkeypatch, ANSWERS)
    assert setup.main(["signin"]) == 0 and lines(capsys) == [{"done": True}]
    assert seen == [("wss://x.example/devices", "pk", "o", "pw", "1")]


def test_a_refusal_is_the_last_line_and_never_holds_the_password(monkeypatch, capsys):
    def refused(*a):
        raise hosted.HostedError("invalid_credentials")

    monkeypatch.setattr(device, "sign_in", refused)
    feed(monkeypatch, ANSWERS)
    assert setup.main(["signin"]) == 1 and lines(capsys)[-1] == {"error": "Sign-in refused: invalid_credentials"}
    feed(monkeypatch, {"email": "o", "password": "pw-7c1", "totp": "1", "extra": 1})
    assert setup.main(["signin"]) == 1
    error = lines(capsys)[-1]["error"]
    assert "extra" in error and "pw-7c1" not in error


def test_the_task_is_registered_for_the_role(monkeypatch, capsys):
    roles = []
    monkeypatch.setattr(tasks, "register", roles.append)
    feed(monkeypatch, {"role": "device"})
    assert setup.main(["task"]) == 0 and roles == ["device"]
    assert setup.main(["other"]) == 2 and "unknown command" in lines(capsys)[-1]["error"]


def test_the_task_script_runs_the_installed_tree(monkeypatch, tmp_path):
    script = tasks.script("main")
    assert "'Clark Supervisor'" in script and "-Argument '-m clark.supervisor'" in script
    assert str(tasks.REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe") in script and "-Priority 4" in script
    assert "$name = 'Clark Device'" in tasks.script("device") and "$other = 'Clark Supervisor'" in tasks.script(
        "device"
    )
    monkeypatch.setattr(tasks, "REPO_ROOT", tmp_path)
    with pytest.raises(tasks.SetupError, match="not installed"):
        tasks.register("main")
