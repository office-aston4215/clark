"""The two scheduled tasks, registered by one function for the installed tree:
`Clark Supervisor` (`-m clark.supervisor`, the Main Computer) and `Clark Device` (`-m clark.device`, a computer that is
only a device). A running one is stopped first (the Supervisor's job object takes its processes along), so a rerun
starts the current code.

Two triggers, each repeating every minute without end: at logon, and once from now (a logon trigger's repetition only
begins at the next logon). Restart-on-failure only covers a failed start, so the repetition is what brings a crashed
process back; IgnoreNew makes it a no-op while one runs. Also: restart on a failed start every minute 999 times (the
most Task Scheduler takes), no run time limit (the default is 72 hours), keep running on battery, normal priority 4
(the default 7 is below normal, and every Clark process inherits it)."""

import subprocess
from typing import Literal

from clark.common.runtime import REPO_ROOT
from clark.common.wsl import SetupError

TASKS = {"main": ("Clark Supervisor", "clark.supervisor"), "device": ("Clark Device", "clark.device")}


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def script(role: Literal["main", "device"]) -> str:
    name, module = TASKS[role]
    other = next(n for r, (n, _) in TASKS.items() if r != role)  # one role a computer: the other's would keep running
    pythonw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    return "; ".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"$name = {_quoted(name)}; $user = $env:USERDOMAIN + '\\' + $env:USERNAME",
            "if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $name }",
            (
                f"$other = {_quoted(other)}; if (Get-ScheduledTask -TaskName $other -ErrorAction SilentlyContinue) "
                "{ Stop-ScheduledTask -TaskName $other; Unregister-ScheduledTask -TaskName $other -Confirm:$false }"
            ),
            (
                f"$a = New-ScheduledTaskAction -Execute {_quoted(str(pythonw))} -Argument '-m {module}' "
                f"-WorkingDirectory {_quoted(str(REPO_ROOT))}"
            ),
            "$t = New-ScheduledTaskTrigger -AtLogOn -User $user",
            "$r = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)).Repetition",
            "$r.StopAtDurationEnd = $false; $t.Repetition = $r",
            "$once = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)",
            "$once.Repetition.StopAtDurationEnd = $false",
            "$p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited",
            (
                "$s = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) "
                "-ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries "
                "-DontStopIfGoingOnBatteries -StartWhenAvailable -Priority 4"
            ),
            (
                "Register-ScheduledTask -TaskName $name -Action $a -Trigger @($t, $once) -Principal $p -Settings $s -Force "
                "| Out-Null"
            ),
            "Start-ScheduledTask -TaskName $name",
        ]
    )


def register(role: Literal["main", "device"]) -> None:
    pythonw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.is_file():
        raise SetupError(f"{pythonw} is missing: the environment is not installed yet.")
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script(role)],
        check=False,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if done.returncode != 0:
        raise SetupError(f"Registering {TASKS[role][0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:400]}")
