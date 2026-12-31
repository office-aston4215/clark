"""`python -m clark.device.setup COMMAND`: the part of setup every Windows computer has; a device-only one has no
`clark.setup`. A command reads its answers as one JSON object on stdin and writes JSON lines on stdout; the last line is
`{"done": true}` or `{"error": ...}`. Nothing is asked with input() or getpass().

- `signin`: `SignIn`; this computer's one sign-in, which the Clark app shares (`clark.device ui-token`).
- `task`: `{"role": "main" | "device"}`; the scheduled task registered and started (`tasks.py`)."""

import json
import sys
from collections.abc import Callable, Mapping
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from clark.common import hosted
from clark.common.wsl import SetupError
from clark.device import tasks

MAIN_LINK = "ws://127.0.0.1:56330/devices"  # the Main Computer's own device app reaches device-link directly


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignIn(_Args):
    url: str = MAIN_LINK  # a device-only computer gives the Main Computer's (wss://.../devices)
    publishable_key: str | None = None  # the sign-in project's; kept when left out
    email: str
    password: str = Field(repr=False)
    totp: str = Field(repr=False)


class Task(_Args):
    role: Literal["main", "device"]


def emit(**line) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


def answered(work: Callable[[], dict | None], *unreachable: type[Exception]) -> int:
    """Runs one command and writes its last line: `done` with what `work` returned, or why not. Returns the exit code.
    `unreachable`: more exceptions that mean a service did not answer (Core's PostgREST ones)."""
    try:
        result = work() or {}
    except ValidationError as e:  # the field and the reason, never the value: it may be a password
        emit(error="; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()))
        return 1
    except hosted.HostedError as e:
        emit(error=f"Sign-in refused: {e.reason}")
        return 1
    except (SetupError, ValueError) as e:
        emit(error=str(e))
        return 1
    except (OSError, httpx.HTTPError, *unreachable) as e:
        emit(error=f"Cannot reach the database or a service ({type(e).__name__}): {e}")
        return 1
    emit(done=True, **result)
    return 0


def dispatch(
    commands: Mapping[str, Callable[[], dict | None]], argv: list[str] | None, *unreachable: type[Exception]
) -> int:
    """`python -m ... COMMAND` for this module and `clark.setup`: the named command's work, or 2 for a name that is
    not one. `unreachable` is passed on to `answered`."""
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command not in commands:
        emit(error=f"unknown command {command!r}: {', '.join(commands)}")
        return 2
    return answered(commands[command], *unreachable)


def signin(args: SignIn) -> hosted.Session:
    from clark.device.__main__ import sign_in

    return sign_in(args.url, args.publishable_key, args.email, args.password, args.totp)


def _signin() -> None:
    signin(SignIn.model_validate_json(sys.stdin.read()))


def _task() -> None:
    tasks.register(Task.model_validate_json(sys.stdin.read()).role)


COMMANDS = {"signin": _signin, "task": _task}


def main(argv: list[str] | None = None) -> int:
    return dispatch(COMMANDS, argv)


if __name__ == "__main__":
    sys.exit(main())
