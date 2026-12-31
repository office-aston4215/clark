"""`python -m clark.setup` as the setup screens drive it: JSON in, JSON lines out, nothing asked; the install, the
sign-in and the migrations."""

import io
import json
import sys
from types import SimpleNamespace

import pytest

from clark.common import hosted
from clark.external import stack
from clark.setup import __main__ as setup
from clark.setup import run


@pytest.fixture(autouse=True)
def _no_models(monkeypatch):
    """`migrate` ends with the models: never this PC's own."""
    monkeypatch.setattr(run, "refresh_models", lambda: None)


def lines(capsys) -> list[dict]:
    return [json.loads(x) for x in capsys.readouterr().out.splitlines()]


def feed(monkeypatch, value) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(value)))


def test_install_answers_are_checked_before_anything_runs(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(run, "_run", ran.append)
    feed(
        monkeypatch,
        {
            "mode": "local",
            "auth_url": "https://a.supabase.co",
            "google_client": {"client_id": "x", "client_secret": "s"},
        },
    )
    assert setup.main(["install"]) == 1 and ran == []
    assert "client_id" in lines(capsys)[-1]["error"]
    feed(monkeypatch, {"mode": "elsewhere", "auth_url": "https://a.supabase.co"})
    assert setup.main(["install"]) == 1 and "mode" in lines(capsys)[-1]["error"]
    feed(monkeypatch, {"mode": "local", "auth_url": "https://a.supabase.co", "tunnel_token": "t"})
    assert setup.main(["install"]) == 1 and "tunnel_token" in lines(capsys)[-1]["error"]  # it comes with the sign-in


def test_install_stores_the_given_secrets_and_reports_the_next_steps(monkeypatch, capsys):
    store = {}
    monkeypatch.setattr(run.keyring, "set_password", lambda s, n, v: store.__setitem__(n, v))
    monkeypatch.setattr(run, "plan_setup", lambda *a: [])
    monkeypatch.setattr(run, "distro_exists", lambda: True)
    monkeypatch.setattr(run, "stored_public", dict)

    async def fails(*a):
        raise run.SetupError("compute refused")

    monkeypatch.setattr(run, "_assign_compute", fails)
    answers = {
        "mode": "local",
        "auth_url": "https://a.supabase.co",
        "google_client": {"client_id": "1.apps.googleusercontent.com", "client_secret": "cs-7b2e"},
    }
    feed(monkeypatch, answers)
    assert setup.main(["install"]) == 1
    out = lines(capsys)
    assert out[-1] == {"error": "compute refused"}
    assert json.loads(store["google.oauth_client"]) == {
        "client_id": "1.apps.googleusercontent.com",
        "client_secret": "cs-7b2e",
    }
    assert all("cs-7b2e" not in json.dumps(x) for x in out)
    from clark.external.stack import Step

    monkeypatch.setattr(run, "plan_setup", lambda *a: [Step("stack_start", ["supabase", "start"])])
    monkeypatch.setattr(run, "resolve_exe", lambda argv: argv)
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=3))
    held = []
    monkeypatch.setattr(run, "hold_distro", lambda: held.append(True))
    feed(monkeypatch, answers)
    assert setup.main(["install"]) == 1
    out = lines(capsys)
    assert {"step": run.LABELS["stack_start"], "i": 1, "n": 6} in out and "exit code 3" in out[-1]["error"]
    assert held == [True]  # the distro is held before the stack starts: nothing else holds it during setup
    feed(monkeypatch, {**answers, "auth_url": "http://a.supabase.co"})
    assert setup.main(["install"]) == 1 and "https" in lines(capsys)[-1]["error"]


def test_every_later_install_step_is_a_step(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(run, "stored_public", dict)
    monkeypatch.setattr(run, "distro_exists", lambda: True)
    monkeypatch.setattr(run, "plan_setup", lambda *a: [])
    monkeypatch.setattr(run, "_install_runtime", lambda *a: ran.append("runtime"))
    monkeypatch.setattr(run, "_install_cloudflared", lambda: ran.append("cloudflared"))
    monkeypatch.setattr(run, "fetch_memory_models", lambda: ran.append("memory"))
    monkeypatch.setattr(run, "fetch_voice_files", lambda prefixes, fetch: ran.append("voice"))
    monkeypatch.setattr(run, "store_loopback_keys", lambda: ran.append("keys"))
    monkeypatch.setattr(run, "store_backup_key", lambda: None)

    async def none_left():
        return False

    monkeypatch.setattr(run, "_owner_next_steps", none_left)
    feed(monkeypatch, {"mode": "local", "auth_url": "https://a.supabase.co"})
    assert setup.main(["install"]) == 0
    steps = [x for x in lines(capsys) if "step" in x]
    assert ran == ["runtime", "cloudflared", "memory", "voice", "keys"]
    assert [(x["i"], x["n"]) for x in steps] == [(i, 5) for i in range(1, 6)]


def test_a_large_download_says_how_far_it_is(monkeypatch, capsys, tmp_path):
    class Response(io.BytesIO):
        def __init__(self, size):
            super().__init__(b"x" * size)
            self.headers = {"Content-Length": str(size)}

    def serve(size):
        response = Response(size)
        monkeypatch.setattr(run.urllib.request, "urlopen", lambda url, timeout: response)

    serve(10 << 20)
    run._download("https://h/a", tmp_path / "a")
    assert [x["progress"] for x in lines(capsys)] == [i / 10 for i in range(1, 11)]
    assert (tmp_path / "a").stat().st_size == 10 << 20
    serve(1000)
    run._download("https://h/b", tmp_path / "b")
    assert lines(capsys) == []  # a small file is there at once


def test_the_backup_key_is_made_once_and_the_line_names_its_page(monkeypatch, capsys):
    store = {}
    monkeypatch.setattr(run.keyring, "get_password", lambda s, n: store.get(n))
    monkeypatch.setattr(run.keyring, "set_password", lambda s, n, v: store.__setitem__(n, v))
    run.store_backup_key()
    key = store[run.BACKUP_KEY]
    (line,) = lines(capsys)
    assert line["log"].endswith("Settings → Backup") and key not in line["log"]
    run.store_backup_key()
    assert store[run.BACKUP_KEY] == key and lines(capsys) == []


def test_hosted_keeps_the_stored_password_and_key_of_the_same_project(monkeypatch, capsys):
    saved = []
    api = "https://b.supabase.co"
    stored = run.Config(
        "hosted", api, "postgresql://postgres:p%40w@db.b.supabase.co:5432/postgres", "sk-1", "https://a.supabase.co"
    )
    monkeypatch.setattr(run, "stored_public", lambda: {"mode": "hosted", "api_url": api})
    monkeypatch.setattr(run.Config, "load", classmethod(lambda cls: stored))
    monkeypatch.setattr(run.Config, "save", lambda self: saved.append(self))
    monkeypatch.setattr(run, "plan_setup", lambda *a: [stack.Step("store_keys", [])])
    monkeypatch.setattr(run, "_install_runtime", lambda *a: (_ for _ in ()).throw(run.SetupError("enough")))
    answers = {"mode": "hosted", "auth_url": "https://a.supabase.co", "hosted": {"api_url": api, "access_token": "t"}}
    feed(monkeypatch, answers)
    assert setup.main(["install"]) == 1 and saved == [stored]
    feed(monkeypatch, {**answers, "hosted": {"api_url": "https://c.supabase.co", "access_token": "t"}})
    assert setup.main(["install"]) == 1 and "database password" in lines(capsys)[-1]["error"]


def test_signin_on_the_main_computer_stores_the_owner_and_one_session(monkeypatch, capsys):
    from clark.device import __main__ as device

    seen = []
    monkeypatch.setattr(
        device,
        "sign_in",
        lambda url, key, email, pw, totp: (
            seen.append(("device", url, key, totp)) or hosted.Session("a", "r", 1, "owner-id")
        ),
    )

    async def key():
        return "pk-stored"

    async def owner(key, user_id):
        seen.append(("owner", key, user_id))

    monkeypatch.setattr(setup, "_publishable_key", key)
    monkeypatch.setattr(setup, "_store_owner", owner)
    feed(monkeypatch, {"email": "o@example.com", "password": "pw", "totp": "111111"})
    assert setup.main(["signin"]) == 0 and lines(capsys) == [{"done": True}]
    assert seen == [
        ("device", "ws://127.0.0.1:56330/devices", "pk-stored", "111111"),
        ("owner", "pk-stored", "owner-id"),
    ]


def test_migrate_applies_the_new_migrations_only_on_a_local_database(monkeypatch, capsys, tmp_path):
    from clark.external.stack import Step

    config = tmp_path / "config.json"
    monkeypatch.setattr(stack, "config_path", lambda: config)
    monkeypatch.setattr(setup, "stored_public", dict)  # never this PC's own config.json
    assert setup.main(["migrate"]) == 0 and "nothing to migrate" in lines(capsys)[0]["log"]  # no config yet
    config.write_text("{}")
    monkeypatch.setattr(stack.Config, "load", classmethod(lambda cls: SimpleNamespace(mode="local")))
    names = ("sync_files", "distro_provision", "stack_start", "migrate", "store_keys")
    monkeypatch.setattr(stack, "plan_setup", lambda *a, **k: [Step(n, [n]) for n in names])
    monkeypatch.setattr(stack, "project_archive", lambda: b"tar")
    monkeypatch.setattr(run, "back_up_first", lambda: None)
    monkeypatch.setattr(stack, "resolve_exe", lambda argv: argv)
    ran = []
    monkeypatch.setattr(
        stack.subprocess, "run", lambda argv, **k: ran.append((argv[0], k["input"])) or SimpleNamespace(returncode=0)
    )
    assert setup.main(["migrate"]) == 0 and lines(capsys) == [{"done": True}]
    assert ran == [("sync_files", b"tar"), ("stack_start", None), ("migrate", None)]
    monkeypatch.setattr(
        stack.subprocess, "run", lambda argv, **k: SimpleNamespace(returncode=4 * (argv[0] == "migrate"))
    )
    assert setup.main(["migrate"]) == 1 and "exit code 4: Applying migrations" in lines(capsys)[-1]["error"]


HAS, NEW = "20260101000000", "20260102000000"


@pytest.fixture
def database(monkeypatch, tmp_path):
    """An existing Local database with migration HAS under a Clark that brings NEW too; `events` is what happened."""
    state = SimpleNamespace(events=[], applied=[HAS], dir=tmp_path / "backups")
    config = tmp_path / "config.json"
    config.write_text("{}")
    monkeypatch.setattr(stack, "config_path", lambda: config)
    monkeypatch.setattr(stack.Config, "load", classmethod(lambda cls: SimpleNamespace(mode="local")))
    monkeypatch.setattr(stack, "project_archive", lambda: b"")
    monkeypatch.setattr(stack, "resolve_exe", lambda argv: argv)
    names = ("sync_files", "stack_start", "migrate")
    monkeypatch.setattr(stack, "plan_setup", lambda *a, **k: [stack.Step(n, [n]) for n in names])
    monkeypatch.setattr(
        stack.subprocess, "run", lambda argv, **k: state.events.append(argv[0]) or SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(run.restore, "repo_migrations", lambda: [HAS, NEW])
    monkeypatch.setattr(run.dump, "_psql", lambda sql: "\n".join(state.applied))  # an empty database prints nothing
    monkeypatch.setattr(run.dump, "BACKUP_DIR", state.dir)
    monkeypatch.setattr(run.dump, "load_key", lambda: b"k")
    monkeypatch.setattr(run.dump, "verify", lambda path, key: state.events.append("verify"))
    monkeypatch.setattr(run, "store_backup_key", lambda: None)
    monkeypatch.setattr(run, "hold_distro", lambda: None)

    async def dump_to(path, key):
        state.events.append("dump")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x")

    monkeypatch.setattr(run.dump, "dump_to", dump_to)
    return state


def test_an_update_backs_the_database_up_before_its_migrations(database, capsys):
    assert setup.main(["migrate"]) == 0
    assert database.events == ["sync_files", "stack_start", "dump", "verify", "migrate"]
    (made,) = database.dir.iterdir()
    assert any(str(made) in x.get("log", "") for x in lines(capsys))


def test_a_failed_backup_stops_the_update(database, monkeypatch, capsys):
    def damaged(path, key):
        raise run.BackupError("record 3 is damaged")

    monkeypatch.setattr(run.dump, "verify", damaged)
    assert setup.main(["migrate"]) == 1 and "record 3 is damaged" in lines(capsys)[-1]["error"]
    assert "migrate" not in database.events and list(database.dir.iterdir()) == []


def test_nothing_pending_makes_no_backup(database):
    database.applied.append(NEW)
    assert setup.main(["migrate"]) == 0 and database.events == ["sync_files", "stack_start", "migrate"]
    database.applied.clear()
    assert setup.main(["migrate"]) == 0 and "dump" not in database.events


def test_an_older_clark_over_a_newer_database_names_the_backup_to_restore(database, monkeypatch, capsys):
    database.applied += [NEW, "20260103000000"]
    files = [
        {"name": "clark-3.dump.enc", "migration": "20260103000000"},
        {"name": "clark-x.dump.enc", "unreadable": True},
        {"name": "clark-2.dump.enc", "migration": NEW},
        {"name": "clark-1.dump.enc", "migration": HAS},
    ]
    monkeypatch.setattr(run.restore, "backups", lambda: files)
    assert setup.main(["migrate"]) == 1 and "migrate" not in database.events
    assert lines(capsys)[-1]["error"].endswith("-m clark.backup restore clark-2.dump.enc")
    files.clear()
    assert setup.main(["migrate"]) == 1 and "no backup" in lines(capsys)[-1]["error"]


@pytest.mark.parametrize("applied", [["20261218100000", "20261230000100"], ["000900", "000903"]])
def test_a_database_from_before_the_squash_is_left_alone_and_named(database, monkeypatch, capsys, applied):
    monkeypatch.setattr(run.restore, "repo_migrations", lambda: ["010000"])
    database.applied = applied
    assert setup.main(["migrate"]) == 1 and not {"dump", "migrate"} & set(database.events)
    assert "db-squash-mark.cmd" in lines(capsys)[-1]["error"]


@pytest.mark.parametrize(("stored", "expected"), [({"mode": "local"}, True), ({}, False)])
def test_an_install_over_existing_data_backs_up_and_a_fresh_one_does_not(database, monkeypatch, stored, expected):
    monkeypatch.setattr(run, "stored_public", lambda: stored)
    monkeypatch.setattr(run, "distro_exists", lambda: True)
    monkeypatch.setattr(run, "plan_setup", lambda *a: [stack.Step("migrate", ["migrate"])])
    monkeypatch.setattr(run, "resolve_exe", lambda argv: argv)
    monkeypatch.setattr(run, "_install_runtime", lambda *a: (_ for _ in ()).throw(run.SetupError("enough")))
    with pytest.raises(run.SetupError, match="enough"):
        run._run(run.Install(mode="local", auth_url="https://a.supabase.co"))
    assert database.events == (["dump", "verify"] if expected else []) + ["migrate"]


@pytest.mark.db
async def test_the_backup_before_an_update_brings_the_old_version_back(db, monkeypatch, tmp_path, capsys):
    """The way back, on the scratch database: the update's own backup, its migration, then the old version's restore."""
    import asyncio

    dump, key, new = run.dump, b"k" * 32, "20990101000000"
    old = run.restore.repo_migrations()
    monkeypatch.setattr(run.restore, "repo_migrations", lambda: [*old, new])
    monkeypatch.setattr(dump, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(dump, "load_key", lambda: key)
    monkeypatch.setattr(dump, "read_keyring", lambda: b"{}")
    monkeypatch.setattr(run, "store_backup_key", lambda: None)
    monkeypatch.setattr(run, "hold_distro", lambda: None)
    await asyncio.to_thread(run.back_up_first)
    (path,) = tmp_path.iterdir()
    assert str(path) in lines(capsys)[-1]["log"]
    monkeypatch.setattr(run.restore, "repo_migrations", lambda: old)  # the old version again
    assert run.restore.checked(path)[0] == key

    def sql(query):
        return dump._psql(query, dump.DRILL_DB, dump.ADMIN).strip()

    async with dump.scratch_database() as name:
        await dump._restore(path, key, name)
        agents = sql("select count(*) from public.agents")
        sql(f"insert into supabase_migrations.schema_migrations (version) values ('{new}')")
        sql("alter table public.agents rename to agents_new")  # what a bad migration does
        await dump._restore(path, key, name)
        assert sql("select max(version) from supabase_migrations.schema_migrations") == old[-1]
        assert sql("select count(*) from public.agents") == agents


def test_migrate_on_hosted_names_what_the_owner_must_apply(monkeypatch, capsys):
    monkeypatch.setattr(stack, "apply_migrations", lambda before: False)
    monkeypatch.setattr(setup, "stored_public", lambda: {"mode": "hosted", "api_url": "https://abc.supabase.co"})
    missing = ["010000"]

    async def read():
        return missing

    monkeypatch.setattr(setup, "_hosted_missing", read)
    assert setup.main(["migrate"]) == 1
    error = lines(capsys)[-1]["error"]
    assert "010000" in error and "link --project-ref abc" in error and "db push --linked" in error
    missing.clear()
    assert setup.main(["migrate"]) == 0 and "every migration" in lines(capsys)[0]["log"]


async def test_a_hosted_database_without_the_function_is_older(monkeypatch):
    from postgrest.exceptions import APIError

    from clark.backup import restore
    from clark.kernel.db import Db

    answer: object = ["1"]

    class FakeDb:
        async def rpc(self, name):
            assert name == "applied_migrations"
            if isinstance(answer, Exception):
                raise answer
            return answer

    async def connect(cfg, actor):
        return FakeDb()

    monkeypatch.setattr(Db, "connect", connect)
    monkeypatch.setattr(setup.Config, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(restore, "repo_migrations", lambda: ["1", "2", "3"])
    assert await setup._hosted_missing() == ["2", "3"]
    answer = APIError({"code": "PGRST202", "message": "no such function"})
    assert await setup._hosted_missing() == ["1", "2", "3"]


@pytest.mark.db
async def test_the_database_tells_its_migrations(db):
    from clark.backup.restore import repo_migrations

    assert set(repo_migrations()) <= set(await db.rpc("applied_migrations"))


def test_the_clark_script_runs_one_process(monkeypatch):
    from clark.supervisor import cli

    ran = []
    monkeypatch.setattr(cli, "run", lambda name: ran.append(name) or 0)
    assert cli.main(["run", "system"]) == 0 and ran == ["system"]
    assert cli.main(["status"]) == 2
