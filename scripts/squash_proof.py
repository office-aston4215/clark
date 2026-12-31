"""Proof that the squashed baseline builds the same database as the migrations it replaced, on the isolated stack.

uv run python scripts/squash_proof.py [<git ref holding the old migrations>]

Database A is the old migrations replayed into an empty database, database B the baseline alone (this checkout).
Compared: pg_dump --schema-only of `public`, every `public` table's rows after the fresh apply (columns with a
volatile default left out, UUID values masked), publication tables, default ACLs, function grants, extensions and
schemas. Prints every differing line; exit 0 only when there is none. The default ref is the parent of the commit
that added this checkout's first migration. The stack is left on this checkout's migrations.
"""

import difflib
import io
import os
import re
import subprocess
import sys
import tarfile

sys.path.insert(0, os.path.dirname(__file__))

import check
import test_stack

CONTAINER = "supabase_db_clark-test"
DUMP_NOISE = re.compile(r"^(--.*|SET .*|SELECT pg_catalog\.set_config.*|\\(un)?restrict .*|\s*)$")
QUERIES = {
    "publication": "select pubname || ' ' || schemaname || '.' || tablename from pg_publication_tables order by 1",
    "publication options": "select pubname || ' ' || puballtables || pubinsert || pubupdate || pubdelete || pubtruncate"
    " from pg_publication order by 1",
    "default acl": "select defaclrole::regrole || ' ' || coalesce(defaclnamespace::regnamespace::text, '-') || ' '"
    " || defaclobjtype::text || ' ' || defaclacl::text from pg_default_acl order by 1",
    "function grants": "select p.oid::regprocedure || ' ' || coalesce(p.proacl::text, '-') || ' '"
    " || p.prosecdef || ' ' || coalesce(array_to_string(p.proconfig, ','), '')"
    " from pg_proc p where p.pronamespace = 'public'::regnamespace order by 1",
    "extensions": "select extname || ' ' || extversion || ' ' || extnamespace::regnamespace from pg_extension order by 1",
    "roles": "select r.rolname || ' ' || rolcanlogin || rolinherit || rolbypassrls || ' ' || coalesce(string_agg("
    "m.member::regrole::text, ',' order by m.member::regrole::text), '-') from pg_roles r"
    " left join pg_auth_members m on m.roleid = r.oid where r.rolname like 'clark%' group by r.rolname, rolcanlogin, rolinherit, rolbypassrls order by 1",
    "schemas": "select nspname from pg_namespace where nspname !~ '^pg_(toast_)?temp_' order by 1",
}
ROWS_SQL = r"""
do $$
declare t text; skip text[];
begin
  create temp table proof_rows (line text);
  for t in select relname from pg_class where relnamespace = 'public'::regnamespace and relkind = 'r' order by 1 loop
    skip := array(select column_name::text from information_schema.columns where table_schema = 'public'
                  and table_name = t and column_default ~ '(now|gen_random_uuid|clock_timestamp|nextval)\(');
    execute format('insert into proof_rows select %L || '' '' || (to_jsonb(x) - %L::text[])::text from public.%I x',
                   t, skip, t);
  end loop;
end $$;
select regexp_replace(line, '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '<uuid>', 'g') as l
from proof_rows order by l;
"""


def psql(sql: str) -> list[str]:
    result = test_stack.wsl(
        "docker",
        "exec",
        "-i",
        CONTAINER,
        "psql",
        "-U",
        "postgres",
        "-At",
        "-q",
        "-v",
        "ON_ERROR_STOP=1",
        input=sql.encode(),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("utf-8").splitlines()


def snapshot() -> dict[str, list[str]]:
    dump = test_stack.wsl(
        "docker", "exec", CONTAINER, "pg_dump", "-U", "postgres", "--schema-only", "--schema=public", "postgres"
    )
    if dump.returncode:
        raise RuntimeError(dump.stderr.decode("utf-8", "replace"))
    sections = {"schema dump": [x for x in dump.stdout.decode("utf-8").splitlines() if not DUMP_NOISE.match(x)]}
    sections["rows"] = psql(ROWS_SQL)
    for name, sql in QUERIES.items():
        sections[name] = psql(sql)
    return sections


def migrations_at(ref: str) -> bytes:
    """A tar of `ref`'s supabase/migrations as clark-test/supabase/migrations/..."""
    raw = subprocess.run(
        ["git", "archive", ref, "supabase/migrations"], cwd=test_stack.ROOT, capture_output=True, check=True
    ).stdout
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(raw)) as src, tarfile.open(fileobj=out, mode="w") as dst:
        for member in src.getmembers():
            if member.isfile():
                data = src.extractfile(member).read()  # type: ignore[union-attr]
                info = tarfile.TarInfo(f"clark-test/{member.name}")
                info.size = len(data)
                dst.addfile(info, io.BytesIO(data))
    return out.getvalue()


def default_ref() -> str:
    first = min((test_stack.ROOT / "supabase" / "migrations").glob("*.sql")).relative_to(test_stack.ROOT)
    added = subprocess.run(
        ["git", "log", "--diff-filter=A", "--format=%H", "-1", "--", first.as_posix()],
        cwd=test_stack.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not added:
        raise RuntimeError(f"{first} is not committed: name the old migrations' ref")
    return f"{added}^"


def build(tar: bytes | None) -> dict[str, list[str]]:
    """Resets the stack with the given migrations (None: this checkout's) and reads it."""
    if not test_stack.sync():
        raise RuntimeError("Could not synchronize the isolated test project.")
    if tar is not None:
        test_stack.wsl("rm", "-rf", f"{test_stack.PROJECT}/supabase/migrations")
        if test_stack.wsl("tar", "-C", "/opt", "-xf", "-", input=tar).returncode:
            raise RuntimeError("Could not place the old migrations.")
    if test_stack.command("start").returncode or not test_stack.run("db", "reset", "--local", "--yes"):
        raise RuntimeError("The reset failed.")
    return snapshot()


def compare(a: dict[str, list[str]], b: dict[str, list[str]]) -> list[str]:
    lines = []
    for name, old in a.items():
        diff = list(difflib.unified_diff(old, b[name], f"A {name}", f"B {name}", n=0, lineterm=""))
        lines += diff
        changed = sum(1 for d in diff[2:] if d[:1] in "+-")
        print(f"{name}: {len(old)} lines in A, {len(b[name])} in B, {changed} differ")
    return lines


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else default_ref()
    lock = check.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = check._take(lock)
    if fd is None:
        print(f"The isolated stack is in use ({lock}).")
        return 1
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        print(f"A: the migrations of {ref}")
        a = build(migrations_at(ref))
        print("B: this checkout's migrations")
        b = build(None)
    finally:
        lock.unlink(missing_ok=True)
    diff = compare(a, b)
    print("\n".join(diff) if diff else "No difference.")
    return 1 if diff else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main())
