import pytest
from postgrest.exceptions import APIError

from clark.kernel import keys
from clark.kernel.keys import Key, KeyStore, NoKey, parse_pair, secret_name, with_key

pytestmark = pytest.mark.db


@pytest.fixture
async def pool(db):
    """Makes api_keys rows through `make(provider, label, priority, **more)`; removes them and Core's reports."""
    made: list[str] = []
    core = await db.core()
    before = {m["id"] for m in await db.select("messages", from_agent=core["id"], to_agent=core["id"], kind="error")}

    async def make(provider: str, label: str, priority: int, **more) -> Key:
        row = await db.insert("api_keys", {"provider": provider, "label": label, "priority": priority, **more})
        made.append(row["id"])
        return Key(row["id"], row["provider"], row["kind"], row["label"], row["region"])

    yield make
    for key_id in made:
        await db.delete("api_keys", id=key_id)
    for m in await db.select("messages", from_agent=core["id"], to_agent=core["id"], kind="error"):
        if m["id"] not in before:
            await db.delete("message_content", id=m["id"])


async def test_usable_skips_broken_and_orders_by_priority(db, pool):
    await pool("anthropic", "second", 2)
    await pool("anthropic", "first", 1)
    third = await pool("anthropic", "third", 3)
    await db.update("api_keys", {"broken": "unauthorized"}, id=third.id)
    assert [k.label for k in await KeyStore(db).usable("anthropic")] == ["first", "second"]


async def test_mark_broken_reports_once(db, pool):
    key = await pool("anthropic", "Spare", 1)
    store = KeyStore(db)
    assert await store.mark_broken(key, "unauthorized") is True
    assert await store.mark_broken(key, "unauthorized") is False
    core = await db.core()
    bodies = [
        m["body"]
        for m in await db.select("messages", from_agent=core["id"], to_agent=core["id"], kind="error")
        if "'Spare'" in m["body"]
    ]
    assert len(bodies) == 1
    assert "anthropic key 'Spare' was refused (unauthorized)" in bodies[0]
    assert (
        "is skipped. Sign in again, or remove it and add a new one, on Settings → Accounts and keys in the Clark app."
        in bodies[0]
    )


async def test_move_keeps_priorities_unique(db, pool):
    a, _, c = [await pool("openai", name, i) for i, name in enumerate("ABC", 1)]

    async def order() -> str:
        return "".join(k.label for k in await KeyStore(db).usable("openai"))

    await db.rpc("api_key_move", p_id=c.id, p_position=1)
    assert await order() == "CAB"
    await db.rpc("api_key_move", p_id=c.id, p_position=3)
    assert await order() == "ABC"
    await db.rpc("api_key_move", p_id=a.id, p_position=9)  # past the end: last
    assert await order() == "BCA"
    assert [r["priority"] for r in await db.select("api_keys", order="priority", provider="openai")] == [1, 2, 3]


async def test_azure_needs_region_and_others_must_not_have_one(db, pool):
    key = await pool("azure", "Seoul", 1, region="koreacentral")
    assert key.region == "koreacentral"
    for bad in ({"provider": "azure"}, {"provider": "google", "region": "x"}, {"provider": "azure", "region": "Korea"}):
        with pytest.raises(APIError):
            await db.insert("api_keys", {"label": "bad", "priority": 9, **bad})


class FakeStore:
    def __init__(self, *labels: str):
        self.pool = [Key(f"id-{i}", "anthropic", "api_key", label) for i, label in enumerate(labels, 1)]
        self.broken: list[str] = []

    async def usable(self, provider: str) -> list[Key]:
        return self.pool

    async def mark_broken(self, key: Key, code: str) -> bool:
        self.broken.append(key.label)
        return True

    async def mark_used(self, key_id: str) -> None:
        self.used = [*getattr(self, "used", []), key_id]


class Refused(Exception):
    pass


@pytest.fixture
def keyring(monkeypatch):
    values: dict[str, str] = {}
    monkeypatch.setattr(keys, "secret", lambda name: values.get(name))
    return values


async def test_with_key_marks_refused_and_uses_next(keyring):
    store = FakeStore("one", "two")
    keyring.update({secret_name("id-1"): "v1", secret_name("id-2"): "v2"})

    async def call(key, value):
        if key.label == "one":
            raise Refused()
        return f"ok-{value}"

    assert await with_key(store, "anthropic", call, lambda e: isinstance(e, Refused)) == "ok-v2"
    assert store.broken == ["one"] and store.used == ["id-2"]


async def test_a_failed_note_of_the_last_use_stops_nothing():
    class Down:
        async def upsert(self, table, row):
            raise OSError("down")

    await KeyStore(Down()).mark_used("k")


async def test_with_key_skips_missing_value_and_other_failures(keyring):
    store = FakeStore("one", "two", "three")
    keyring.update({secret_name("id-2"): "v2", secret_name("id-3"): "v3"})

    async def call(key, value):
        if key.label == "two":
            raise RuntimeError("boom")
        return "ok"

    assert await with_key(store, "anthropic", call, lambda e: isinstance(e, Refused)) == "ok"
    assert store.broken == []


async def test_with_key_raises_no_key_when_none_usable(keyring):
    async def call(key, value):
        raise RuntimeError(f"failed {key.label}")

    with pytest.raises(
        NoKey, match=r"No usable anthropic key; add one on Settings → Accounts and keys in the Clark app\."
    ):
        await with_key(FakeStore(), "anthropic", call, lambda e: False)
    keyring.update({secret_name("id-1"): "v1", secret_name("id-2"): "v2"})
    with pytest.raises(RuntimeError, match="failed two"):
        await with_key(FakeStore("one", "two"), "anthropic", call, lambda e: False)


async def test_with_key_reports_no_key_when_every_key_was_refused(keyring):
    keyring.update({secret_name("id-1"): "v1", secret_name("id-2"): "v2"})
    store = FakeStore("one", "two")

    async def refuse(key, value):
        raise Refused()

    with pytest.raises(NoKey, match="No usable anthropic key"):
        await with_key(store, "anthropic", refuse, lambda e: isinstance(e, Refused))
    assert store.broken == ["one", "two"]

    async def mixed(key, value):  # one refused, one failed otherwise: the other failure is what is raised
        raise Refused() if key.label == "one" else RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await with_key(FakeStore("one", "two"), "anthropic", mixed, lambda e: isinstance(e, Refused))
    with pytest.raises(RuntimeError, match="boom"):  # the other order: still the other failure
        await with_key(FakeStore("two", "one"), "anthropic", mixed, lambda e: isinstance(e, Refused))


async def test_with_key_goes_on_when_marking_fails(keyring):
    keyring.update({secret_name("id-1"): "v1", secret_name("id-2"): "v2"})

    class Failing(FakeStore):
        async def mark_broken(self, key, code):
            raise OSError("db down")

    async def call(key, value):
        if key.label == "one":
            raise Refused()
        return "ok"

    assert await with_key(Failing("one", "two"), "anthropic", call, lambda e: isinstance(e, Refused)) == "ok"


def test_parse_pair():
    assert parse_pair("anthropic/claude-opus-4-5") == {"provider": "anthropic", "model": "claude-opus-4-5"}
    assert parse_pair("local/org/model:q4") == {"provider": "local", "model": "org/model:q4"}  # split at the first /
    for bad, said in (
        ("claude-opus-4-5", "provider/model"),
        ("claude_sdk/m", "anthropic, openai, google or local"),
        ("openai/", "provider/model"),
    ):
        with pytest.raises(ValueError, match=said):
            parse_pair(bad)


def test_codex_homes_live_beside_clarks_config_on_windows_and_under_the_data_folder_elsewhere(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from clark.kernel import keys

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(keys, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(keys, "os", SimpleNamespace(name="nt"))  # the data folder may be exFAT, which has no ACLs
    assert keys.codex_home("k1") == tmp_path / "local" / "Clark" / "codex" / "k1"
    monkeypatch.setattr(keys, "os", SimpleNamespace(name="posix"))
    assert keys.codex_home("k1") == tmp_path / "data" / "codex" / "k1"


def test_a_chatgpt_key_has_its_value_when_its_codex_home_is_signed_in(tmp_path, monkeypatch):
    from clark.kernel import keys

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # never the real one
    monkeypatch.setattr(keys, "DATA_ROOT", tmp_path)
    chatgpt = keys.Key("k1", "openai", "token", "Plus")
    assert keys.codex_home("k1").is_relative_to(tmp_path)
    assert not keys.has_value(chatgpt)
    keys.codex_home("k1").mkdir(parents=True)
    (keys.codex_home("k1") / "auth.json").write_text("{}", encoding="utf-8")
    assert not keys.has_value(chatgpt)  # Clark's stamp is what a finished sign-in leaves
    (keys.codex_home("k1") / keys.SIGNED_IN).write_text("", encoding="utf-8")
    assert keys.has_value(chatgpt)
    monkeypatch.setattr(keys, "secret", lambda name: "v" if name == "key.k2" else None)
    assert keys.has_value(keys.Key("k2", "openai", "api_key", "API"))
    assert not keys.has_value(keys.Key("k3", "anthropic", "token", "Max"))


def test_a_new_codex_home_is_restricted_to_its_owner_once(tmp_path, monkeypatch):
    from clark.kernel import keys

    seen: list = []
    monkeypatch.setattr(keys, "_owner_only", seen.append)
    keys.write_codex_config(tmp_path / "k1")
    keys.write_codex_config(tmp_path / "k1")
    assert seen == [tmp_path / "k1"]
    if keys.os.name == "nt":
        monkeypatch.undo()
        keys.write_codex_config(tmp_path / "k2")
        import subprocess

        acl = subprocess.run(["icacls", str(tmp_path / "k2")], capture_output=True, text=True, check=True).stdout
        assert not any(entry in acl for entry in ("(I)", "SYSTEM", "Administrators")), acl  # nothing inherited


def test_a_failed_restriction_leaves_no_open_folder_and_the_next_call_restricts_again(tmp_path, monkeypatch):
    from clark.kernel import keys

    def refuse(home):
        raise OSError("denied")

    monkeypatch.setattr(keys, "_owner_only", refuse)
    with pytest.raises(OSError):
        keys.write_codex_config(tmp_path / "k1")
    assert not (tmp_path / "k1").exists()
    seen: list = []
    monkeypatch.setattr(keys, "_owner_only", seen.append)
    keys.write_codex_config(tmp_path / "k1")
    assert seen == [tmp_path / "k1"]


def test_the_codex_config_locks_down_what_clark_does_not_use(tmp_path):
    import tomllib

    from clark.kernel.keys import write_codex_config

    write_codex_config(tmp_path / "k1")
    config = tomllib.loads((tmp_path / "k1" / "config.toml").read_text(encoding="utf-8"))
    assert config["cli_auth_credentials_store"] == "file" and config["project_doc_max_bytes"] == 0
    assert config["web_search"] == "disabled"
    off = {
        "apps",
        "plugins",
        "remote_plugin",
        "goals",
        "hooks",
        "image_generation",
        "sleep_tool",
        "guardian_approval",
        "external_agent_memory_import",
        "in_app_browser",
        "in_app_local_automation",
        "computer_use",
        "browser_use",
        "browser_use_external",
        "browser_use_full_cdp_access",
    }
    assert config["features"] == dict.fromkeys(off, False)
    write_codex_config(tmp_path / "k2", "ephemeral")  # an API key: held in memory, never written
    api = tomllib.loads((tmp_path / "k2" / "config.toml").read_text(encoding="utf-8"))
    assert api == {**config, "cli_auth_credentials_store": "ephemeral"}
