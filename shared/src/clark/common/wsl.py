"""Where and how Clark starts WSL and other Windows executables (shared by setup and the supervisor)."""

import os
import shutil
from pathlib import Path

from clark.common.runtime import REPO_ROOT

DISTRO = "clark-db"
DB_CONTAINER = "supabase_db_clark"  # supabase/config.toml project_id "clark"


class SetupError(Exception):
    pass


def keep_alive(seconds: str = "infinity") -> list[str]:
    """Holds the distro open while it runs: WSL stops a distro when no Windows process is attached to it, and the
    stack's containers go down with it."""
    return ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", "/bin/sleep", seconds]


def resolve_exe(argv: list[str]) -> list[str]:
    """Absolute executable path; Windows would otherwise also search the current directory,
    so a binary planted in the repository could run instead (npx also needs npx.cmd)."""
    if argv[0] == "wsl.exe":
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wsl.exe")
    else:
        exe = shutil.which(argv[0])
        if exe is None:
            raise SetupError(f"{argv[0]} was not found.")
        resolved = Path(exe).resolve()
        if resolved.is_relative_to(REPO_ROOT) or resolved.is_relative_to(Path.cwd().resolve()):
            raise SetupError(
                f"{argv[0]} resolves to a file inside the repository or the current folder; not running it: {resolved}"
            )
    return [exe, *argv[1:]]


def exe_cwd(argv: list[str]) -> str:
    # wsl.exe translates its working directory; the repository's drive may not be mounted in
    # the distro, so start WSL from the Windows folder (always on the mounted system drive).
    if argv[0] == "wsl.exe":
        return os.environ.get("SystemRoot", r"C:\Windows")
    return str(REPO_ROOT)
