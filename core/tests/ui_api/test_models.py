"""The model ops of Settings without the database (a fake one) or the real keyring: keys with sealed values and the
ChatGPT device-code sign-in (a fake Codex), local models, compute and voice."""

import asyncio
import base64
import http.client
import io
import itertools
import json
import os
import sys
import types
import uuid

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from keyring.errors import KeyringError

from clark.protocol import seal, ui
from clark.ui_api import models as page
from clark.ui_api import ops, views
from clark.ui_api import seal as seal_key
from clark.voice import models as voice_models

CALLER = ops.Caller(str(uuid.uuid4()), "android")
SECRET = "sk-ant-secret"


class FakeDb:
    def __init__(self):
        self.keys: list[dict] = []
        self.limits: list[dict] = []
        self.windows: list[dict] = []
        self.rpcs: list[tuple] = []
        self.settings = {
            "compute": {"stt": "cpu"},
            "voice.stt": [],
            "voice.tts": [],
            "memory.model": None,
            "schedules.default_timezone": "Asia/Seoul",
        }
        self.agents: list[dict] = []
        self.turns: list[dict] = []
        self.beats: list[dict] = []
        self.ids = itertools.count(1)

    def _table(self, table):
        return {
            "api_keys": self.keys,
            "model_limits": self.limits,
            "agents": self.agents,
            "voice_turns": self.turns,
            "heartbeats": self.beats,
            "key_budgets": [],
            "key_windows": self.windows,
        }[table]

    async def select(self, table, *, gt=None, order=None, **eq):
        return [dict(r) for r in self._table(table) if all(r[k] == v for k, v in eq.items())]

    async def insert(self, table, row):
        row = {"id": f"id{next(self.ids)}", "broken": None, **row}
        self.keys.append(row)
        return dict(row)

    async def update(self, table, values, **eq):
        if table == "settings":
            self.settings[eq["key"]] = values["value"]
            return
        for r in self.keys:
            if r["id"] == eq["id"]:
                r.update(values)

    async def delete(self, table, **eq):
        t = self._table(table)
        t[:] = [r for r in t if not all(r[k] == v for k, v in eq.items())]

    async def rpc(self, name, **args):
        self.rpcs.append((name, args))

    async def setting(self, key):
        return self.settings[key]

    def invalidate_settings(self):
        pass  # nothing is cached here


@pytest.fixture
def env(monkeypatch, tmp_path):
    page._signins.clear()
    db, kept = FakeDb(), {}
    private = seal.private_raw(X25519PrivateKey.generate())
    kept[seal_key.ENTRY] = base64.b64encode(private).decode()
    monkeypatch.setattr(page.keyring, "set_password", lambda svc, name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(page.keyring, "delete_password", lambda svc, name: kept.pop(name))
    monkeypatch.setattr(page.keyring, "get_password", lambda svc, name: kept.get(name))
    monkeypatch.setattr(seal_key, "opened", lambda s: seal.unseal(base64.b64decode(kept[seal_key.ENTRY]), s))
    monkeypatch.setattr(page, "codex_home", lambda key_id: tmp_path / "codex" / key_id)
    return db, kept, seal.public_of(private)


async def call(db, op: str, **args) -> ui.Outcome:
    return await ops.run(db, ui.Call(request=uuid.uuid4(), op=op, args=args), CALLER)


def sealed(public: str, text: str) -> dict:
    return {"sealed": seal.seal(public, text)}


def audits(db):
    return [a for n, a in db.rpcs if n == "audit_write"]


async def test_add_opens_the_sealed_value_into_the_keyring_and_appends_last(env):
    db, kept, public = env
    assert (await call(db, "key.add", provider="anthropic", label="Work", value=sealed(public, SECRET))).ok
    assert (await call(db, "key.add", provider="anthropic", label="회사 키", token=True, value=sealed(public, "t"))).ok
    first, second = db.keys
    assert (first["kind"], first["priority"], second["kind"], second["priority"]) == ("api_key", 1, "token", 2)
    assert kept[f"key.{first['id']}"] == SECRET
    assert audits(db)[0]["p_details"] == {
        "provider": "anthropic",
        "label": "Work",
        "kind": "api_key",
        "device": CALLER.device_id,
    }
    assert SECRET not in repr(db.rpcs)
    plain = await call(db, "key.add", provider="anthropic", label="x", value=SECRET)  # not sealed: refused
    other = await call(
        db, "key.add", provider="anthropic", label="y", value=sealed(seal.public_of(b"\x01" * 32), SECRET)
    )
    assert (plain.code, other.code) == ("invalid", "invalid") and len(db.keys) == 2
    assert (await call(db, "key.add", provider="anthropic", label="Work", value=sealed(public, "z"))).code == "refused"


async def test_add_refusals_leave_no_row(env, monkeypatch):
    db, _, public = env
    v = sealed(public, "v")
    for args in (
        {"provider": "google", "label": "x", "token": True, "value": v},
        {"provider": "azure", "label": "x", "value": v},
        {"provider": "azure", "label": "x", "region": "Korea Central", "value": v},
        {"provider": "openai", "label": "x", "region": "koreacentral", "value": v},
        {"provider": "openai", "label": "x"},  # an API key needs its value
        {"provider": "openai", "label": "x", "token": True, "value": v},  # a ChatGPT key takes none
        {"provider": "openai", "label": "", "value": v},
    ):
        assert not (await call(db, "key.add", **args)).ok, args

    def boom(*a):
        raise KeyringError("locked")

    monkeypatch.setattr(page.keyring, "set_password", boom)
    out = await call(db, "key.add", provider="openai", label="x", value=v)
    assert out.code == "failed" and "nothing was saved" in out.message and not db.keys


async def test_move_replace_rm_and_the_states(env, monkeypatch):
    db, kept, public = env
    for label in ("one", "two"):
        await call(db, "key.add", provider="openai", label=label, value=sealed(public, label))
    one, two = db.keys
    assert (await call(db, "key.move", provider="openai", label="two", position=1)).ok
    assert ("api_key_move", {"p_id": two["id"], "p_position": 1}) in db.rpcs
    two["broken"] = "unauthorized"
    db.limits.append({"credential": two["id"], "model": "m", "until": "2099-01-01T00:00:00+00:00"})
    assert page._state(two, db.limits) == "broken (unauthorized)"
    assert page._state(one, [{"credential": one["id"], "model": "gpt-x", "until": "2099"}]) == "limited"
    assert (
        await call(db, "key.replace", provider="openai", label="two")
    ).code == "refused"  # only a ChatGPT sign-in is renewed
    assert (await call(db, "key.rm", provider="openai", label="two")).ok
    assert db.keys == [one] and f"key.{two['id']}" not in kept
    assert (await call(db, "key.rm", provider="openai", label="two")).code == "not_found"
    kept.pop(f"key.{one['id']}")
    assert page._state(one, []) == "missing value"


def test_a_key_shows_only_its_masked_hint_and_a_chatgpt_key_its_account(tmp_path):
    body = "x" * 20  # fake values: a vendor prefix, filler and the last four
    assert page.hint("sk-ant-" + body + "a91f") == "sk-ant-…a91f"
    assert page.hint("sk-proj-" + body + "3d2e") == "sk-proj-…3d2e"
    assert page.hint("AIza" + body + "Qm8x") == "AIza…Qm8x"
    assert page.hint(body + "0123") == "…0123"
    assert page.hint("short") is None and page.hint(None) is None
    payload = base64.urlsafe_b64encode(b'{"email": "me@example.com", "sub": "x"}').decode().rstrip("=")
    auth = {"tokens": {"id_token": f"h.{payload}.s", "access_token": "t"}}
    (tmp_path / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
    assert page.account(tmp_path) == "me@example.com"
    assert page.account(tmp_path / "none") is None
    (tmp_path / "auth.json").write_text('{"tokens": {"id_token": "garbage"}}', encoding="utf-8")
    assert page.account(tmp_path) is None


async def test_the_view_lists_each_key_with_its_hint(env, monkeypatch):
    db, _, public = env
    monkeypatch.setattr(page, "loaded", set)
    monkeypatch.setattr(page, "_detected", list)
    monkeypatch.setattr(page, "local_models", list)
    value = "sk-ant-" + "y" * 20 + "a91f"
    await call(db, "key.add", provider="anthropic", label="Work", value=sealed(public, value))
    (key,) = (await views.VIEWS["models"].read(db, {}))["keys"]
    assert key["hint"] == "sk-ant-…a91f" and "yyyy" not in repr(key)


async def test_a_key_tells_its_limits_and_its_last_use(env, monkeypatch):
    db, _, public = env
    for name, value in (("loaded", set), ("_detected", list), ("local_models", list)):
        monkeypatch.setattr(page, name, value)
    await call(db, "key.add", provider="anthropic", label="Work", value=sealed(public, SECRET))
    id_ = db.keys[0]["id"]
    db.limits += [
        {"credential": id_, "model": m, "until": u} for m, u in (("opus", "2099-01-02"), ("haiku", "2099-01-01"))
    ]
    db.beats.append({"kind": "key", "id": id_, "at": "2026-12-20T14:02:00+00:00"})
    (key,) = (await views.VIEWS["models"].read(db, {}))["keys"]
    assert key["limits"] == [{"model": "haiku", "until": "2099-01-01"}, {"model": "opus", "until": "2099-01-02"}]
    assert key["state"] == "limited" and key["used_at"] == "2026-12-20T14:02:00+00:00"
    assert (await call(db, "key.rm", provider="anthropic", label="Work")).ok and db.beats == []


FAKE_CODEX = """
import os, pathlib, sys, time
print("\\x1b[1mOpen https://auth.openai.com/codex/device and enter ABCD-12345\\x1b[0m", flush=True)
if sys.argv[1] != "fail":
    time.sleep(1 if sys.argv[1] == "ok" else 60)
    (pathlib.Path(os.environ["CODEX_HOME"]) / "auth.json").write_text("{}", encoding="utf-8")
sys.exit(1 if sys.argv[1] == "fail" else 0)
"""


@pytest.fixture
def codex(monkeypatch, tmp_path):
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    outcome = {"ending": "ok"}
    real = asyncio.create_subprocess_exec

    def run(program, *args, **kw):
        assert args == ("login", "--device-auth")
        return real(sys.executable, str(script), outcome["ending"], **kw)

    monkeypatch.setattr(page.asyncio, "create_subprocess_exec", run)
    monkeypatch.setitem(sys.modules, "codex_cli_bin", types.SimpleNamespace(bundled_codex_path=lambda: "codex"))
    monkeypatch.setattr(page, "write_codex_config", lambda h: h.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(page, "codex_env", lambda h: {**os.environ, "CODEX_HOME": str(h)})
    return outcome


async def test_a_chatgpt_key_signs_in_with_a_device_code(env, codex):
    db, kept, _ = env
    out = await call(db, "key.add", provider="openai", label="Plus", token=True)
    assert (out.data["url"], out.data["code"]) == ("https://auth.openai.com/codex/device", "ABCD-12345"), out
    (row,) = db.keys
    assert page._state(row, []) == "signing in" and not audits(db)
    await page._signins[row["id"]].task
    assert page._signins[row["id"]].state == "done"
    home = page.codex_home(row["id"])
    assert (home / page.SIGNED_IN).is_file() and audits(db) and seal_key.ENTRY in kept and len(kept) == 1


async def test_removing_a_key_stops_its_sign_in(env, codex):
    db, _, _ = env
    codex["ending"] = "slow"  # still waiting for the owner when it is stopped
    assert (await call(db, "key.add", provider="openai", label="Plus", token=True)).ok
    key_id = db.keys[0]["id"]
    first = page._signins[key_id]
    again = await call(db, "key.replace", provider="openai", label="Plus")  # the lost code: a new sign-in replaces it
    await first.proc.wait()
    assert again.data["code"] == "ABCD-12345" and first.task.cancelled() and db.keys
    second = page._signins[key_id]
    assert second is not first
    assert (await call(db, "key.rm", provider="openai", label="Plus")).ok
    await second.proc.wait()
    await asyncio.sleep(0)
    assert second.task.done()
    assert key_id not in page._signins and not (page.codex_home(key_id) / page.SIGNED_IN).exists()


async def test_an_unfinished_sign_in_leaves_no_key(env, codex):
    db, _, _ = env
    codex["ending"] = "fail"
    out = await call(db, "key.add", provider="openai", label="Plus", token=True)
    assert out.ok
    signin = page._signins[db.keys[0]["id"]]
    await signin.task
    assert db.keys == [] and not audits(db) and signin.state == "failed"


async def test_cancel_ends_the_sign_in_and_its_new_key(env, codex, monkeypatch):
    db, _, _ = env
    for name, value in (("loaded", set), ("_detected", list), ("local_models", list)):
        monkeypatch.setattr(page, name, value)
    codex["ending"] = "slow"
    made = (await call(db, "key.add", provider="openai", label="Plus", token=True)).data
    (listed,) = (await views.VIEWS["models"].read(db, {}))["sign_ins"]
    assert listed == {"id": made["id"], "state": "waiting", "until": made["until"]}
    proc = page._signins[db.keys[0]["id"]].proc
    assert (await call(db, "key.sign_in_cancel", id=made["id"])).data == {"state": "cancelled"}
    assert await proc.wait() != 0 and db.keys == []
    assert (await call(db, "key.sign_in_cancel", id=made["id"])).data == {"state": "cancelled"}  # again: how it ended
    assert (await call(db, "key.sign_in_cancel", id="nope")).code == "not_found"


async def test_a_new_code_works_before_and_after_the_old_one_ran_out(env, codex, monkeypatch):
    db, _, _ = env
    codex["ending"] = "slow"
    first = (await call(db, "key.add", provider="openai", label="Plus", token=True)).data
    again = await call(db, "key.add", provider="openai", label="Plus", token=True)  # still waiting: taken over
    assert again.ok and again.data["id"] != first["id"] and len(db.keys) == 1
    await call(db, "key.sign_in_cancel", id=again.data["id"])
    monkeypatch.setattr(page, "SIGNIN_SECONDS", 0.05)
    assert (await call(db, "key.add", provider="openai", label="Plus", token=True)).ok
    signin = page._signins[db.keys[0]["id"]]
    await signin.task
    assert signin.state == "expired" and db.keys == []
    assert (await call(db, "key.add", provider="openai", label="Plus", token=True)).ok
    await page._signins[db.keys[0]["id"]].task


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(page.llm, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(page, "_reload", lambda: False)
    return tmp_path / "models"


async def test_model_add_and_rm(env, folder, tmp_path):
    db, _, _ = env
    src = tmp_path / "Qwen3-8B.gguf"
    src.write_bytes(b"gguf")
    out = await call(db, "model.add", source=str(src))
    assert (
        out.data == {"name": "Qwen3-8B", "runtime_running": False}
        and (folder / "Qwen3-8B.gguf").read_bytes() == b"gguf"
    )
    assert (await call(db, "model.add", source=str(src))).code == "refused"
    for bad in (
        {"source": str(src), "name": "bad name"},
        {"source": str(tmp_path / "x.bin")},
        {"source": "http://example.com/m.gguf"},
    ):
        assert (await call(db, "model.add", **bad)).code == "invalid"
    assert (await call(db, "model.add", source=str(tmp_path / "missing.gguf"))).code == "not_found"
    for share in (r"\\host\share\m.gguf", "//host/share/m.gguf", r"\\?\C:\m.gguf", "m.gguf"):
        assert (await call(db, "model.add", source=share)).code == "invalid", share
    assert not list(folder.glob("*.part"))
    assert page.local_models() == [{"name": "Qwen3-8B", "bytes": 4}]
    db.agents.append({"slug": "a", "model": {"provider": "local", "model": "Qwen3-8B"}})
    assert "is used by a." in (await call(db, "model.rm", name="Qwen3-8B")).message
    db.agents.clear()
    assert (await call(db, "model.rm", name="Qwen3-8B")).ok and not (folder / "Qwen3-8B.gguf").exists()
    assert (await call(db, "model.rm", name="Qwen3-8B")).code == "not_found"


async def test_the_view_says_what_runs_a_model_and_who_uses_it(env, folder, monkeypatch):
    db, _, _ = env
    folder.mkdir()
    (folder / "Qwen.gguf").write_bytes(b"x")
    monkeypatch.setattr(page, "_detected", lambda: [page.compute.Device("CPU", "cpu", "x")])
    monkeypatch.setattr(page, "loaded", lambda: None)  # nothing answers on the runtime's port
    db.settings |= {"compute": {"llm": "GPU.0", "stt": "CPU"}, "memory.model": {"provider": "local", "model": "Qwen"}}
    view = await views.VIEWS["models"].read(db, {})
    assert [m["use"] for m in view["built_in"]] == ["embed", "rerank", "stt", "tts"]
    assert view["runtime"] is False and view["models"][0]["used_by"] == ["Memory"]
    assert view["compute"]["cpu_instead"] == {"llm": "was not detected on this computer"}
    out = await call(db, "model.rm", name="Qwen")
    assert out.code == "refused" and "is used by Memory." in out.message and (folder / "Qwen.gguf").exists()


async def test_compute_set(env, monkeypatch):
    db, _, _ = env
    gpu = page.compute.Device("GPU.0", "Arc", "openvino")
    installed = []
    monkeypatch.setattr(page, "_detected", lambda: [gpu])
    monkeypatch.setattr(
        page.compute, "check", lambda use, device, detected: None if device == "GPU.0" else "no such device"
    )
    monkeypatch.setattr(page.llm, "install_for", installed.append)
    assert (await call(db, "compute.set", use="llm", device="GPU.0")).ok
    assert installed == [gpu] and db.settings["compute"] == {"stt": "cpu", "llm": "GPU.0"}
    assert (await call(db, "compute.set", use="stt", device="NPU")).message == "no such device"


async def test_voice_edit_and_stats(env):
    db, _, _ = env
    assert (await call(db, "voice.edit", stt=[{"provider": "elevenlabs", "model": "scribe_v1"}])).ok
    assert db.settings["voice.stt"] == [{"provider": "elevenlabs", "model": "scribe_v1"}]
    assert (await call(db, "voice.edit")).code == "invalid"
    assert (await call(db, "voice.edit", tts=[{"provider": "nope"}])).code == "invalid"
    db.turns += [
        {
            "marks": {"final": v, "first_sound": v * 10},
            "stt": "azure",
            "tts": None if v == 3 else "local",
            "created_at": f"t{i}",
        }
        for i, v in enumerate((5, 1, 4, 2, 3))
    ]
    stats = (await call(db, "voice.stats")).data
    assert stats["turns"] == 5 and stats["stages"]["final"] == {"n": 5, "median": 3, "p90": 5}
    assert stats["stages"]["core_signalled"] == {"n": 0, "median": None, "p90": None}
    assert stats["used"] == {"stt": {"azure": "t4"}, "tts": {"local": "t3"}}


async def test_voice_voices(env, monkeypatch):
    db, _, _ = env
    local = (await call(db, "voice.voices", provider="local")).data
    pinned = {n.rsplit("/", 1)[1].removesuffix(".json") for n in voice_models.VOICE_FILES if "/voice_styles/" in n}
    assert {v["id"] for v in local["voices"]} == pinned and local["default"] in pinned
    assert (await call(db, "voice.voices", provider="system")).code == "invalid"

    async def refuse(provider, store):
        raise httpx.HTTPStatusError("", request=httpx.Request("GET", "https://x"), response=httpx.Response(401))

    monkeypatch.setattr(page.tokens, "voices", refuse)
    refused = await call(db, "voice.voices", provider="elevenlabs")
    assert refused.code == "failed" and "HTTP 401" in refused.message and "read voices" in refused.message


async def test_a_replaced_credential_is_counted(env, codex):
    db, _, _ = env
    before = page.replaced.copy()
    await call(db, "key.add", provider="openai", label="Plus", token=True)
    (row,) = db.keys
    await page._signins[row["id"]].task
    assert page.replaced == before  # a new key changes the key ids, which is seen already
    row["broken"] = "unauthorized"
    db.limits.append({"credential": row["id"], "model": "m", "until": "2099-01-01T00:00:00+00:00"})
    db.windows += [
        {"key_id": k, "span": "week", "percent": 90, "resets_at": None, "read_at": "2026-12-23T00:00:00+00:00"}
        for k in (row["id"], "other")
    ]
    assert (await call(db, "key.replace", provider="openai", label="Plus")).ok
    await page._signins[row["id"]].task
    assert page.replaced - before == {"openai": 1}
    assert row["broken"] is None and not db.limits
    assert [w["key_id"] for w in db.windows] == ["other"]  # what the old account used is not the new one's


async def test_a_download_cut_short_is_no_model(env, folder, monkeypatch):
    db, _, _ = env

    def cut(source, timeout):
        response = http.client.HTTPResponse(
            types.SimpleNamespace(
                makefile=lambda mode: io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nGGUF")
            )
        )
        response.begin()
        return response

    monkeypatch.setattr(page.urllib.request, "urlopen", cut)
    out = await call(db, "model.add", source="https://example.com/big.gguf")
    assert out.code == "failed" and "96" in out.message
    assert list(folder.iterdir()) == []
