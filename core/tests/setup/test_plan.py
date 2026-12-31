import hashlib
import io
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from clark.external import stack
from clark.external.stack import SUPABASE_CLI_VERSION, plan_setup, project_archive
from clark.setup import run
from clark.setup.run import SetupError, keys_from_status
from clark.voice import models as voice_models

LOCAL_EXISTING = ["sync_files", "distro_provision", "stack_start", "migrate", "store_keys"]


def names(steps):
    return [s.name for s in steps]


def joined(step):
    return " ".join(step.argv)


def test_local_fresh():
    steps = plan_setup("local", distro_exists=False)
    assert names(steps) == ["wsl_install", *LOCAL_EXISTING]
    assert steps[2].argv[-2:] == ["/opt/clark-db/wsl.sh", "provision"]
    assert steps[3].argv[-2:] == ["/opt/clark-db/wsl.sh", "start"]


def test_local_reinstall():
    # provision and start always run: no-ops when everything is in place, a repair otherwise
    steps = plan_setup("local", distro_exists=True)
    assert names(steps) == LOCAL_EXISTING
    assert not any("reset" in joined(s) for s in steps)


def test_local_steps_need_no_drive_mount():
    # the repository may sit on a drive WSL does not mount: no --cd, no /mnt paths
    steps = plan_setup("local", distro_exists=True)
    for step in steps:
        assert "--cd" not in step.argv
        assert "/mnt/" not in joined(step)
        assert "--exec" in step.argv
    assert steps[0].argv[-3:] == ["sh", "-c", "rm -rf /opt/clark-db/supabase/migrations && tar -C /opt -xf -"]


def test_project_archive():
    with tarfile.open(fileobj=io.BytesIO(project_archive())) as tar:
        members = {m.name: m for m in tar.getmembers()}
        script = tar.extractfile("clark-db/wsl.sh").read()
    assert all(name.startswith("clark-db/") for name in members)
    assert "clark-db/supabase/config.toml" in members
    assert any(n.startswith("clark-db/supabase/migrations/") and n.endswith(".sql") for n in members)
    assert not any("/.temp" in n or "/.branches" in n for n in members)
    assert all(m.uid == 0 and m.gid == 0 for m in members.values())
    assert b"\r\n" not in script


def _git_bash() -> str:
    """Git for Windows' own bash: the one on PATH may be WSL's launcher, which would run the script in a distro."""
    git = shutil.which("git")
    assert git
    return str(next(b for p in Path(git).parents if (b := p / "bin" / "bash.exe").is_file()))


def test_wsl_script_parses_and_refuses_no_command():
    """Only the dispatch is run: `provision` and `start` change a distro and are never run by a test."""
    script = str(Path(stack.__file__).with_name("wsl.sh"))
    bash = _git_bash()
    assert subprocess.run([bash, "-n", script], check=False).returncode == 0
    done = subprocess.run([bash, script], capture_output=True, text=True, check=False)
    assert done.returncode == 2 and "provision | start" in done.stderr
    text = Path(script).read_text(encoding="utf-8")
    start = text[text.index("start_stack() {") : text.index("\n}\n", text.index("start_stack() {"))]
    assert "install_" not in start and "configure_docker" not in start  # the watchdog's start never provisions


def test_docker_that_never_answers_ends_the_step_with_its_cause():
    """Only `start_docker`'s text runs, in Git Bash with fakes: no distro, no service, no waiting."""
    text = Path(stack.__file__).with_name("wsl.sh").read_text(encoding="utf-8")
    start = text.index("start_docker() {")
    function = text[start : text.index("\n}\n", start) + 3]
    fakes = (
        "set -euo pipefail\nDOCKER_WAIT_SECONDS=180\nps() { echo systemd; }\nsystemctl() { :; }\n"
        "sleep() { SECONDS=$((SECONDS + 1)); }\ndocker() { echo 'Cannot connect to the Docker daemon' >&2; return 1; }\n"
    )
    done = subprocess.run(
        [_git_bash(), "-c", fakes + function + "start_docker"], capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 1
    assert "did not start within 3 minutes: Cannot connect to the Docker daemon" in done.stderr
    assert "\nDOCKER_WAIT_SECONDS=180\n" in text


@pytest.mark.parametrize(("clock", "runs"), [("/dev/null", True), ("/nowhere", False)])
def test_only_wsl_sets_the_clock(clock, runs):
    """timesyncd and WSL's own time service undo each other: the clock then runs 3 % fast and steps back every 32 s."""
    text = Path(stack.__file__).with_name("wsl.sh").read_text(encoding="utf-8")
    start = text.index("one_clock() {")
    function = text[start : text.index("\n}\n", start) + 3].replace("/dev/ptp_hyperv", clock)
    fakes = 'set -euo pipefail\nps() { echo systemd; }\nsystemctl() { echo "systemctl $*"; }\n'
    done = subprocess.run(
        [_git_bash(), "-c", fakes + function + "one_clock"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0
    assert ("systemctl disable --now systemd-timesyncd" in done.stdout) is runs
    begins = text.index("start_stack() {")
    assert "one_clock" in text[begins : text.index("\n}\n", begins)]  # an update runs `start`, not `provision`


def test_keys_from_status_prefers_service_role_jwt():
    text = (
        'API_URL="http://127.0.0.1:56321"\nDB_URL="postgresql://db"\n'
        'SECRET_KEY="sb_secret_x"\nSERVICE_ROLE_KEY="eyJjwt"\n'
    )
    assert keys_from_status(text) == ("http://127.0.0.1:56321", "postgresql://db", "eyJjwt")
    no_jwt = 'API_URL="a"\nDB_URL="d"\nSECRET_KEY="sb_secret_x"\n'
    assert keys_from_status(no_jwt) == ("a", "d", "sb_secret_x")


def test_keys_from_status_error_names_only():
    text = 'API_URL="http://secret-free"\nDB_URL="postgresql://postgres:pw@x"\nREST_URL="r"\n'
    with pytest.raises(SetupError) as e:
        keys_from_status(text)
    message = str(e.value)
    assert "API_URL" in message and "DB_URL" in message and "REST_URL" in message
    assert "pw@x" not in message and "secret-free" not in message


def test_supabase_cli_pin_is_the_same_in_wsl_sh():
    script = Path(stack.__file__).with_name("wsl.sh").read_text(encoding="utf-8")
    assert f"\nSUPABASE_CLI_VERSION={SUPABASE_CLI_VERSION}\n" in script
    for step in plan_setup("hosted", False, project_ref="x")[:2]:
        assert f"supabase@{SUPABASE_CLI_VERSION}" in step.argv


def test_hosted():
    steps = plan_setup("hosted", False, project_ref="abcdefgh")
    assert names(steps) == ["link", "migrate", "store_keys"]
    assert "abcdefgh" in steps[0].argv
    assert not any("wsl" in joined(s) for s in steps)


def test_migrate_is_up_not_reset():
    local = next(s for s in plan_setup("local", True) if s.name == "migrate")
    hosted = next(s for s in plan_setup("hosted", False, project_ref="x") if s.name == "migrate")
    assert "migration up" in joined(local)
    assert "db push" in joined(hosted)
    for step in (local, hosted):
        assert "reset" not in joined(step)


async def test_setup_fills_compute(monkeypatch):
    """Every unset use from the detection; llm seeded from the build kind an earlier setup stored (D-CH)."""
    from clark.kernel import compute
    from clark.kernel.compute import Device
    from clark.setup import run

    detected = [Device("CPU", "cpu", "c"), Device("GPU.0", "intel_gpu", "g"), Device("NPU", "npu", "n")]
    written = []

    class FakeDb:
        async def setting(self, key):
            return {"rerank": "CPU"}

        async def update(self, table, values, **eq):
            written.append((table, values, eq))

    async def connect(cfg, actor):
        return FakeDb()

    monkeypatch.setattr(compute, "detect", lambda: detected)
    monkeypatch.setattr(run.Config, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(run.Db, "connect", connect)
    assert await run._assign_compute(None, "cpu") == detected[0]
    expected = {
        "llm": "CPU",
        "stt": "GPU.0",
        "tts": "GPU.0",
        "embed.index": "GPU.0",
        "embed.query": "NPU",
        "rerank": "CPU",
    }
    assert written == [("settings", {"value": expected}, {"key": "compute"})]
    with pytest.raises(SetupError, match="Build cuda"):
        await run._assign_compute("cuda", None)


def test_loopback_keys_made_once(monkeypatch):
    store = {}
    monkeypatch.setattr(run.keyring, "get_password", lambda service, name: store.get((service, name)))
    monkeypatch.setattr(
        run.keyring, "set_password", lambda service, name, value: store.update({(service, name): value})
    )
    run.store_loopback_keys()
    first = {name: store[("clark.core", name)] for name in ("mem.loopback_key", "control.key")}
    assert all(len(v) >= 43 for v in first.values())  # 32 random bytes as URL-safe base64
    assert first["mem.loopback_key"] != first["control.key"]
    run.store_loopback_keys()
    assert {name: store[("clark.core", name)] for name in first} == first


def test_setup_fetches_memory_and_voice_models(tmp_path, monkeypatch):
    """One model step (D-CJ): the two memory exports with pinned packages in a throwaway uv environment, then
    every voice file from a pinned revision, checked against its pinned SHA-256. What is present is kept."""
    for name, (url, sha) in voice_models.VOICE_FILES.items():
        assert re.fullmatch(r"[0-9a-f]{64}", sha), name
        assert re.match(r"https://(huggingface\.co|raw\.githubusercontent\.com)/.+/[0-9a-f]{40}/", url), name
    for name in (
        "whisper-large-v3-turbo-int8/openvino_encoder_model.bin",
        "silero_vad.onnx",
        "smart-turn-v3.2-int8.onnx",
        "supertonic-3/onnx/vector_estimator.onnx",
    ):
        assert name in voice_models.VOICE_FILES

    monkeypatch.setattr(run, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(voice_models, "VOICE_DIR", tmp_path / "voice")
    monkeypatch.setattr(run, "resolve_exe", lambda argv: argv)
    exports, fetched, served = [], [], {}

    def export(argv, **kw):
        exports.append(argv)
        Path(argv[-1]).mkdir(parents=True)
        (Path(argv[-1]) / "openvino_model.xml").touch()
        return subprocess.CompletedProcess(argv, 0)

    def fetch(url, path):
        fetched.append(url)
        path.write_bytes(served.get(url, b"model"))

    good = hashlib.sha256(b"model").hexdigest()
    monkeypatch.setattr(run.subprocess, "run", export)
    monkeypatch.setattr(
        voice_models, "VOICE_FILES", {"a.onnx": ("https://h/a", good), "d/b.json": ("https://h/b", good)}
    )
    served["https://h/b"] = b"tampered"
    run.fetch_memory_models()
    with pytest.raises(SetupError, match=r"d/b\.json does not match its pinned SHA-256"):
        voice_models.fetch_voice_files(("",), fetch)
    assert [a[-1] for a in exports] == [
        str(tmp_path / "memory" / f"{n}.part") for n in ("bge-m3-int8", "reranker-int8")
    ]
    cli = exports[0]
    assert "--no-project" in cli and all("==" in cli[i + 1] for i, arg in enumerate(cli) if arg == "--with")
    assert "export openvino -m BAAI/bge-m3 --task feature-extraction --weight-format int8" in " ".join(cli)
    assert sorted(p.name for p in (tmp_path / "memory").iterdir()) == ["bge-m3-int8", "reranker-int8"]
    assert (tmp_path / "voice" / "a.onnx").read_bytes() == b"model"
    assert not (tmp_path / "voice" / "d" / "b.json").exists()
    assert not list((tmp_path / "voice").rglob("*.part"))

    served.clear()
    exports.clear(), fetched.clear()
    run.fetch_memory_models()
    voice_models.fetch_voice_files(("",), fetch)
    assert exports == [] and fetched == ["https://h/b"]  # present models are kept
    assert (tmp_path / "voice" / "d" / "b.json").read_bytes() == b"model"


@pytest.fixture
def exporter(tmp_path, monkeypatch):
    """The memory exports under tmp_path; `state.runs` counts them, and each writes `state.text`, or fails."""
    state = SimpleNamespace(runs=0, text="old", code=0, dir=tmp_path / "memory")

    def export(argv, **kw):
        state.runs += 1
        Path(argv[-1]).mkdir(parents=True)
        if state.text:
            (Path(argv[-1]) / "openvino_model.xml").write_text(state.text)
        return subprocess.CompletedProcess(argv, state.code)

    monkeypatch.setattr(run, "MEMORY_DIR", state.dir)
    monkeypatch.setattr(run, "resolve_exe", lambda argv: argv)
    monkeypatch.setattr(run.subprocess, "run", export)
    state.models = lambda: [(p / "openvino_model.xml").read_text() for p in sorted(state.dir.iterdir())]
    return state


def test_a_bumped_export_pin_replaces_the_model_only_with_a_whole_one(exporter, monkeypatch):
    run.fetch_memory_models()
    run.fetch_memory_models()
    assert exporter.runs == 2 and exporter.models() == ["old", "old"]
    pinned = [a.replace("nncf==3.5.0", "nncf==9.9.9") for a in run.OPTIMUM_CLI]
    monkeypatch.setattr(run, "OPTIMUM_CLI", pinned)
    for code, text in ((1, "half"), (0, "")):  # the exporter failed; it said it worked and left no model
        exporter.code, exporter.text = code, text
        with pytest.raises(SetupError, match="Exporting BAAI/bge-m3"):
            run.fetch_memory_models()
        assert (exporter.dir / "bge-m3-int8" / "openvino_model.xml").read_text() == "old"
    exporter.code, exporter.text = 0, "new"
    run.fetch_memory_models()
    assert exporter.models() == ["new", "new"]  # and nothing else is left in the folder
    runs = exporter.runs
    run.fetch_memory_models()
    assert exporter.runs == runs


def test_an_export_from_before_the_marker_is_kept_until_a_pin_changes(exporter, monkeypatch):
    for folder in run.MEMORY_EXPORTS:
        (exporter.dir / folder).mkdir(parents=True)
        (exporter.dir / folder / "openvino_model.xml").write_text("old")
    run.fetch_memory_models()
    assert exporter.runs == 0  # gigabytes: not fetched again for want of a marker
    monkeypatch.setattr(run, "OPTIMUM_CLI", [*run.OPTIMUM_CLI, "--with", "x==1"])
    exporter.text = "new"
    run.fetch_memory_models()
    assert exporter.models() == ["new", "new"]


def test_a_model_in_use_stays_and_the_export_is_not_made_twice(exporter, monkeypatch):
    run.fetch_memory_models()
    monkeypatch.setattr(run, "OPTIMUM_CLI", [*run.OPTIMUM_CLI, "--with", "x==1"])
    exporter.text = "new"
    rename = Path.rename

    def held(self, target):
        if self.name == "bge-m3-int8":
            raise PermissionError(13, "in use")
        return rename(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", held)
        with pytest.raises(SetupError, match="bge-m3-int8"):
            run.fetch_memory_models()
    assert (exporter.dir / "bge-m3-int8" / "openvino_model.xml").read_text() == "old" and exporter.runs == 3
    run.fetch_memory_models()
    assert exporter.models() == ["new", "new"] and exporter.runs == 4


def test_a_swap_cut_short_keeps_the_old_model(exporter):
    run.fetch_memory_models()
    (exporter.dir / "bge-m3-int8").rename(exporter.dir / "bge-m3-int8.old")
    run.fetch_memory_models()
    assert exporter.runs == 2 and exporter.models() == ["old", "old"]


def test_a_bumped_voice_pin_replaces_the_file_only_with_the_pinned_one(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_models, "VOICE_DIR", tmp_path)
    (tmp_path / "a.onnx").write_bytes(b"old")
    new = hashlib.sha256(b"new").hexdigest()
    monkeypatch.setattr(voice_models, "VOICE_FILES", {"a.onnx": ("https://h/a", new)})
    with pytest.raises(SetupError, match="does not match"):
        voice_models.fetch_voice_files(("",), lambda url, path: path.write_bytes(b"tampered"))
    assert (tmp_path / "a.onnx").read_bytes() == b"old"
    voice_models.fetch_voice_files(("",), lambda url, path: path.write_bytes(b"new"))
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [("a.onnx", b"new")]


def test_an_update_fetches_the_bumped_models_and_a_failure_does_not_stop_it(tmp_path, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(run, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(run, "fetch_memory_models", lambda: ran.append("memory"))
    monkeypatch.setattr(run, "fetch_voice_files", lambda prefixes, fetch: ran.append("voice"))
    run.refresh_models()
    assert ran == []  # setup never fetched any here
    (tmp_path / "memory").mkdir()
    run.refresh_models()
    assert ran == ["memory", "voice"]

    def offline():
        raise SetupError("Exporting BAAI/bge-m3 failed with exit code 1.")

    monkeypatch.setattr(run, "fetch_memory_models", offline)
    run.refresh_models()
    assert "keeps the models it has" in capsys.readouterr().out


class PoolDb:
    """Just the reads `run.owner_next_steps` makes."""

    def __init__(self, models, settings, keys):
        self.models, self.settings, self.keys = models, settings, keys

    async def select(self, table, **kw):
        if table == "agents":
            assert kw == {"enabled": True}  # one that is off needs no model yet
            return [{"slug": f"a{i}", "model": m} for i, m in enumerate(self.models)]
        assert table == "api_keys"
        return [k for k in self.keys if k["provider"] == kw["provider"]]

    async def setting(self, key):
        return self.settings[key]


async def test_owner_next_steps(monkeypatch):
    """Setup's closing lines (D-DY) while an Agent has no model or a keyed provider in use has no usable key."""
    monkeypatch.setattr("clark.kernel.keys.secret", lambda name: "x")  # every key has its keyring value
    settings = {
        "voice.stt": [{"provider": "local"}, {"provider": "azure"}],
        "voice.tts": [{"provider": "local"}],
        "memory.model": None,
    }
    pair = {"provider": "anthropic", "model": "claude-opus-4-5"}
    lan = {"provider": "openai", "model": "llama", "base_url": "http://h/v1", "credential": "lan"}  # needs no pool key
    keys = [
        {"id": f"id-{p}", "provider": p, "kind": "api_key", "label": "L", "region": None}
        for p in ("anthropic", "azure")
    ]

    assert not await run.owner_next_steps(PoolDb([pair, lan, {"provider": "local", "model": "g"}], settings, keys))
    for models, values, pool in (
        ([pair, None], settings, keys),  # an Agent with no model
        ([pair], settings, keys[:1]),  # azure in voice.stt has no key
        ([pair], {**settings, "memory.model": {"provider": "google", "model": "g"}}, keys),  # memory's provider
    ):
        assert await run.owner_next_steps(PoolDb(models, values, pool))
