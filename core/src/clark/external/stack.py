"""Clark's Supabase stack: the commands that install, start and migrate it (`plan_setup`, pure; `wsl.sh` runs them in
the distro), the files it is given, and `apply_migrations` for an update or a restore."""

import io
import subprocess
import sys
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from clark.common.config import Config, config_path
from clark.common.runtime import REPO_ROOT
from clark.common.wsl import DISTRO, SetupError, exe_cwd, resolve_exe

UBUNTU_IMAGE = "Ubuntu-24.04"
PROJECT_DIR = "/opt/clark-db"  # inside the distro
SUPABASE_CLI_VERSION = "3.5.0"  # same pin as wsl.sh
SUPABASE_WIN = ["npx", "--yes", f"supabase@{SUPABASE_CLI_VERSION}"]  # Hosted: CLI on Windows
SYNC_FILES = f"rm -rf {PROJECT_DIR}/supabase/migrations && tar -C /opt -xf -"

LABELS = {
    "wsl_install": "Installing WSL and the distro",
    "sync_files": "Copying the project files into the distro",
    "distro_provision": "Preparing the distro (Docker Engine, Supabase CLI)",
    "stack_start": "Starting the Supabase stack",
    "migrate": "Applying migrations",
    "store_keys": "Storing keys",
    "link": "Linking the hosted project",
}


@dataclass(frozen=True)
class Step:
    name: str
    argv: list[str]


def _as_root(*args: str) -> list[str]:
    # --exec: no shell, no --cd; the repository may be on a drive WSL does not mount.
    return ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", *args]


def in_distro(*args: str) -> list[str]:
    """wsl.sh (shipped into /opt/clark-db by sync_files): `provision`, `start`, or `supabase <args>` in
    /opt/clark-db."""
    return _as_root("bash", f"{PROJECT_DIR}/wsl.sh", *args)


def plan_setup(mode: Literal["local", "hosted"], distro_exists: bool, project_ref: str = "") -> list[Step]:
    if mode == "hosted":
        return [
            Step("link", [*SUPABASE_WIN, "link", "--project-ref", project_ref]),
            Step("migrate", [*SUPABASE_WIN, "db", "push", "--linked", "--yes"]),
            Step("store_keys", []),  # prompted values, written by the runner
        ]
    steps = []
    if not distro_exists:
        steps.append(Step("wsl_install", ["wsl.exe", "--install", UBUNTU_IMAGE, "--name", DISTRO, "--no-launch"]))
    # The rest always runs: each is a no-op when already in place and a repair otherwise.
    steps += [
        # runner streams the project archive (clark-db/...) on stdin; adds/updates, and the migrations folder is the
        # repository's (a squash deletes files: an old one left there would be applied again)
        Step("sync_files", _as_root("sh", "-c", SYNC_FILES)),
        Step("distro_provision", in_distro("provision")),
        Step("stack_start", in_distro("start")),
        Step("migrate", in_distro("migration", "up")),
        Step("store_keys", in_distro("status", "-o", "env")),  # runner captures, never prints
    ]
    return steps


def project_archive() -> bytes:
    """tar of what the Local stack needs, rooted at clark-db/ for extraction under /opt:
    wsl.sh and supabase/ (without .temp/.branches, which hold a Hosted link made on Windows)."""

    def as_root(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if info.name.split("/")[-1] in (".temp", ".branches"):
            return None
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        return info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(REPO_ROOT / "supabase", "clark-db/supabase", filter=as_root)
        script = (Path(__file__).parent / "wsl.sh").read_bytes().replace(b"\r\n", b"\n")
        info = as_root(tarfile.TarInfo("clark-db/wsl.sh"))
        assert info is not None  # as_root drops only .temp and .branches
        info.size, info.mode = len(script), 0o755
        tar.addfile(info, io.BytesIO(script))
    return buf.getvalue()


MIGRATION_STEPS = ("sync_files", "stack_start", "migrate")


def apply_migrations(before: Callable[[], None] | None = None) -> bool:
    """The repository's migrations newer than the Local database (an update, a restore): the files go into the distro,
    the stack is started (a paused Clark holds nothing up) and `migration up` applies them, as setup's steps of those
    names do. `before` runs once the stack is up, with nothing migrated yet; its error ends it there. False when there
    is no Local database here: Hosted applies them in setup's install, a device has none."""
    if not config_path().is_file() or Config.load().mode != "local":
        return False
    for step in plan_setup("local", distro_exists=True):
        if step.name not in MIGRATION_STEPS:
            continue
        if before and step.name == "migrate":
            before()
        stdin = project_archive() if step.name == "sync_files" else None
        try:  # the child's output goes to stderr: stdout carries only the JSON lines
            code = subprocess.run(
                resolve_exe(step.argv), check=False, cwd=exe_cwd(step.argv), input=stdin, stdout=sys.stderr
            ).returncode
        except OSError:
            raise SetupError(f"{step.argv[0]} was not found.") from None
        if code != 0:
            raise SetupError(f"Step failed with exit code {code}: {LABELS[step.name]}.")
    return True
