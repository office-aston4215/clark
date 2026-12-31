"""On-demand isolated Supabase project. No installed configuration or database is modified.

uv run python scripts/test_stack.py --pytest core/tests/... -q
uv run python scripts/test_stack.py --role clark_agent --pytest core/tests/agent -q  # Clark's code with that role's key
uv run python scripts/test_stack.py --pgtap
uv run python scripts/test_stack.py --stop  # keeps this project's volumes
"""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "/opt/clark-test"
NAME = "clark-test"  # the project_id `archive` writes; Supabase names every container supabase_<service>_<project_id>
DB_CONTAINER = f"supabase_db_{NAME}"
sys.path.insert(0, str(ROOT / "shared" / "src"))

from clark.common.config import Config
from clark.common.wsl import DISTRO, exe_cwd, resolve_exe


def wsl(*args: str, input: bytes | None = None) -> subprocess.CompletedProcess:
    argv = ["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", *args]
    return subprocess.run(resolve_exe(argv), cwd=exe_cwd(argv), input=input, capture_output=True, check=False)


def command(*args: str) -> subprocess.CompletedProcess:
    return wsl("supabase", "--workdir", PROJECT, *args)


def archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path in sorted((ROOT / "supabase").rglob("*")):
            rel = path.relative_to(ROOT / "supabase")
            if not path.is_file() or any(p.startswith(".") for p in rel.parts):
                continue
            data = path.read_bytes()
            if rel.as_posix() == "config.toml":
                config = data.decode().replace('project_id = "clark"', 'project_id = "clark-test"')
                config = re.sub(r"\b5632(\d)\b", r"5643\1", config)
                data = config.encode()
            info = tarfile.TarInfo(f"clark-test/supabase/{rel.as_posix()}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sync() -> bool:
    """The project's migrations and tests become the repository's: a file deleted here is deleted there."""
    if wsl("rm", "-rf", f"{PROJECT}/supabase/migrations", f"{PROJECT}/supabase/tests").returncode:
        return False
    result = wsl("tar", "-C", "/opt", "-xf", "-", input=archive())
    return result.returncode == 0


def run(*args: str) -> bool:
    result = command(*args)
    if args[:2] != ("db", "reset"):
        print(result.stdout.decode("utf-8", "replace"))
    print(result.stderr.decode("utf-8", "replace"), file=sys.stderr)
    return result.returncode == 0


def yield_to_installed() -> None:
    """The installed Clark's containers share this VM and its disk. clark-test's get an eighth of the default CPU weight
    (it counts only while the CPU is full), and its database answers a commit before the disk has it: a VM that dies
    loses the last test rows, nothing else. Both stay with the containers; a reset makes a new database container.
    Touches containers of clark-test only: the label finds them and every name must end in the project's."""
    found = wsl("docker", "ps", "--filter", f"label=com.supabase.cli.project={NAME}", "--format", "{{.Names}}")
    names = found.stdout.decode().split()
    if found.returncode or DB_CONTAINER not in names or not all(n.endswith(f"_{NAME}") for n in names):
        raise RuntimeError(f"The containers of {NAME} are not the expected ones; none was changed: {names}")
    if wsl("docker", "update", "--cpu-shares", "128", *names).returncode:
        raise RuntimeError(f"Could not lower the CPU weight of {NAME}.")
    sql = ["alter system set synchronous_commit = off", "select pg_reload_conf()"]
    if wsl(
        "docker",
        "exec",
        DB_CONTAINER,
        "psql",
        "-U",
        "supabase_admin",
        "-d",
        "postgres",
        "-q",
        *(arg for line in sql for arg in ("-c", line)),
    ).returncode:
        raise RuntimeError(f"Could not relax the commits of {NAME}.")


def prepare(*, reset: bool = False, role: str = "") -> None:
    if not sync():
        raise RuntimeError("Could not synchronize the isolated test project.")
    # start/status can print credentials: capture both, never relay their output.
    if command("start").returncode:
        raise RuntimeError("Could not start clark-test; check its Docker containers and ports 56430-56439.")
    yield_to_installed()
    status = command("status", "-o", "json")
    if status.returncode:
        raise RuntimeError("Could not inspect clark-test.")
    values = json.loads(status.stdout)
    profile = {
        "mode": "local",
        "api_url": values["API_URL"],
        "db_url": values["DB_URL"],
        "service_key": values["SERVICE_ROLE_KEY"],
        "auth_url": values["API_URL"] + "/auth/v1",
    }
    os.environ["CLARK_TEST_PROFILE"] = json.dumps(profile)
    Config.load_test()  # validate before migrations or any Python test
    os.environ |= {"CLARK_TEST_JWT_SECRET": values["JWT_SECRET"], "CLARK_TEST_ROLE": role}
    if not (run("db", "reset", "--local", "--yes") if reset else run("migration", "up")):
        raise RuntimeError("Isolated test migrations failed.")
    if reset:
        yield_to_installed()  # a new database container


def main() -> int:
    if sys.argv[1:] == ["--stop"]:
        return 0 if run("stop") else 1
    import check

    args = sys.argv[1:]
    reset = "--reset" in args
    args = [arg for arg in args if arg != "--reset"]
    role = args.pop(args.index("--role") + 1) if "--role" in args else ""
    args = [arg for arg in args if arg != "--role"]
    return check.main(tuple(args), prepare=lambda: prepare(reset=reset, role=role))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    os.environ["PYTHONUTF8"] = "1"
    raise SystemExit(main())
