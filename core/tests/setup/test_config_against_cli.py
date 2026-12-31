"""supabase/config.toml must load in the Supabase CLI installed in clark-db (format changes between
CLI versions broke setup once). Read-only: copies the file into a fresh /tmp dir and runs
`supabase status` there; never start, stop or reset."""

import io
import subprocess
import tarfile
import uuid

import pytest

from clark.common.runtime import REPO_ROOT
from clark.common.wsl import DISTRO, exe_cwd, resolve_exe
from clark.setup.run import _text

pytestmark = pytest.mark.wsl

CLI = "/usr/local/bin/supabase"
CONFIG_ERRORS = (
    "no longer supported",
    "failed to load config",
    "update supabase/config.toml",
    "invalid config",
    "failed to parse",
)


def _wsl(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    argv = ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", *args]
    return subprocess.run(resolve_exe(argv), cwd=exe_cwd(argv), input=stdin, capture_output=True, check=False)


@pytest.fixture
def check_dir():
    listed = subprocess.run(
        resolve_exe(["wsl.exe", "-l", "-q"]), cwd=exe_cwd(["wsl.exe"]), capture_output=True, check=False
    )
    if DISTRO not in _text(listed.stdout).split() or _wsl("/usr/bin/test", "-x", CLI).returncode:
        pytest.skip(f"{DISTRO} with {CLI} is not installed")
    name = f"clark-config-check-{uuid.uuid4().hex}"
    yield name
    _wsl("/bin/rm", "-r", f"/tmp/{name}")


def test_config_loads_in_installed_cli(check_dir):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(REPO_ROOT / "supabase" / "config.toml", f"{check_dir}/supabase/config.toml")
    assert _wsl("/usr/bin/tar", "-C", "/tmp", "-xf", "-", stdin=buf.getvalue()).returncode == 0

    res = _wsl(CLI, "--workdir", f"/tmp/{check_dir}", "status")
    # stdout may hold the running stack's keys: report only matching lines, from stderr first
    lines = (_text(res.stderr) + "\n" + _text(res.stdout)).splitlines()
    errors = [ln for ln in lines if any(e in ln.lower() for e in CONFIG_ERRORS)]
    assert not errors, "\n".join(errors)
