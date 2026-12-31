"""Marks an installed database, migrated to the last version before the squash, as at the squashed baseline.

uv run python scripts/db_squash_mark.py [<database container>]   (scripts\\db-squash-mark.cmd runs it)

Refuses unless the database's migration history is exactly BEFORE_SQUASH (that database's schema is the baseline's:
scripts/squash_proof.py). On the installed Clark (the default container) it takes a backup first. Then, in one
transaction, the history becomes the baseline's single row.
Prints the history before and after. Run once; a database already marked is left alone.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared" / "src"))

from clark.common.wsl import DISTRO, exe_cwd, resolve_exe

INSTALLED = "supabase_db_clark"
BEFORE_SQUASH = ["000900", "000901", "000902", "000903"]
HISTORY = "supabase_migrations.schema_migrations"


def psql(container: str, sql: str) -> list[str]:
    argv = [
        "wsl.exe",
        "-d",
        DISTRO,
        "-u",
        "root",
        "--exec",
        "docker",
        "exec",
        "-i",
        container,
        "psql",
        "-U",
        "postgres",
        "-At",
        "-q",
        "-v",
        "ON_ERROR_STOP=1",
        "postgres",
    ]
    result = subprocess.run(resolve_exe(argv), cwd=exe_cwd(argv), input=sql.encode(), capture_output=True, check=False)
    if result.returncode:
        raise SystemExit(f"psql on {container} failed: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8").splitlines()


def history(container: str) -> list[str]:
    return psql(container, f"select version || ' ' || coalesce(name, '') from {HISTORY} order by version")


def show(title: str, rows: list[str]) -> None:
    print(f"{title}: {len(rows)} rows" + (f", {rows[0]} ... {rows[-1]}" if rows else ""))


def main() -> int:
    container = sys.argv[1] if len(sys.argv) > 1 else INSTALLED
    baseline = min((ROOT / "supabase" / "migrations").glob("*.sql"))  # the oldest; later migrations follow it
    version, name = baseline.stem.split("_", 1)
    if not re.fullmatch(r"\d{6}", version) or not re.fullmatch(r"[a-z0-9_]+", name):
        raise SystemExit(f"Unexpected migration file name: {baseline.name}")
    before = history(container)
    show("History before", before)
    if before and before[0].split(" ")[0] == version:  # later migrations may have been applied since
        print("Already marked: nothing to do.")
        return 0
    versions = [row.split(" ")[0] for row in before]
    if versions != BEFORE_SQUASH:
        print(
            f"Refused: the history must be {', '.join(BEFORE_SQUASH)}. Install the last Clark before 1.0.0 and run "
            "setup first, then run this again."
        )
        return 1
    if container == INSTALLED:
        print("Taking a backup first (python -m clark.backup) ...")
        if subprocess.run(resolve_exe(["uv", "run", "python", "-m", "clark.backup"]), cwd=ROOT, check=False).returncode:
            print("Refused: the backup failed, nothing was changed.")
            return 1
    psql(
        container,
        f"""
begin;
lock table {HISTORY} in exclusive mode;
do $$ begin
  if (select string_agg(version, ' ' order by version) from {HISTORY}) is distinct from '{" ".join(versions)}' then
    raise exception 'the history changed while it was read; nothing was changed';
  end if;
end $$;
delete from {HISTORY};
insert into {HISTORY} (version, name, statements) values ('{version}', '{name}', '{{}}');
commit;
""",
    )
    show("History after", history(container))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main())
