import asyncio
import subprocess
import threading
from typing import ClassVar

import pytest

from clark.common.testing import made_since
from clark.external import llm
from clark.kernel import compute
from clark.kernel.compute import Device

CPU = Device("CPU", "cpu", "Intel(R) Core(TM) Ultra 7 258V")
GPU = Device("GPU.0", "intel_gpu", "Intel(R) Arc(TM) 140V GPU (16GB) (iGPU)")
NPU = Device("NPU", "npu", "Intel(R) AI Boost")
CUDA = Device("CUDA:0", "nvidia_gpu", "NVIDIA GeForce RTX 4090")


class FakeCore:
    available_devices = ("CPU", "GPU.0", "NPU")
    names: ClassVar = {"CPU": "ignored: the CPU comes from the OS", "GPU.0": GPU.name, "NPU": NPU.name}

    def get_property(self, device, name):
        assert name == "FULL_DEVICE_NAME"
        return self.names[device]


@pytest.fixture
def probes(monkeypatch):
    monkeypatch.setattr(compute, "_cpu_name", lambda: CPU.name)
    monkeypatch.setattr(compute, "_ov_core", FakeCore)
    monkeypatch.setattr(compute, "_nvidia_smi", lambda: "C:/Windows/System32/nvidia-smi.exe")
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="0, NVIDIA GeForce RTX 4090\n")

    monkeypatch.setattr(compute.subprocess, "run", run)
    return seen


def test_detect_merges_probes(probes, monkeypatch):
    assert compute.detect() == [CPU, GPU, NPU, CUDA]
    assert probes == [["C:/Windows/System32/nvidia-smi.exe", "--query-gpu=index,name", "--format=csv,noheader"]]

    def broken():
        raise RuntimeError("no OpenVINO plugin")

    monkeypatch.setattr(compute, "_ov_core", broken)
    assert compute.detect() == [CPU, CUDA]  # a failing probe is skipped, the others still listed


def test_no_nvidia_smi_means_no_cuda(probes, monkeypatch):
    monkeypatch.setattr(compute, "_nvidia_smi", lambda: None)
    assert compute.detect() == [CPU, GPU, NPU]
    assert probes == []


@pytest.fixture
def no_system_nvidia(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path / "windows"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "programs"))
    monkeypatch.setenv("PATH", "")
    ran = []
    monkeypatch.setattr(compute.subprocess, "run", lambda argv, **kw: ran.append(argv))
    return ran


def test_nvidia_smi_in_the_current_folder_is_not_run(tmp_path, monkeypatch, no_system_nvidia):
    planted = tmp_path / "work"
    planted.mkdir()
    (planted / "nvidia-smi.exe").write_bytes(b"MZ")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("PATH", str(planted))  # on PATH too: still the current folder
    assert compute._nvidia_smi() is None
    assert compute._nvidia() == [] and no_system_nvidia == []


def test_nvidia_smi_found_on_path_or_in_the_driver_folder(tmp_path, monkeypatch, no_system_nvidia):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    driver = tmp_path / "windows" / "System32"
    driver.mkdir(parents=True)
    (driver / "nvidia-smi.exe").write_bytes(b"MZ")
    assert compute._nvidia_smi() == str(driver / "nvidia-smi.exe")  # PATH empty: the driver's own place
    on_path = tmp_path / "bin"
    on_path.mkdir()
    (on_path / "nvidia-smi.exe").write_bytes(b"MZ")
    monkeypatch.setenv("PATH", str(on_path))
    assert compute._nvidia_smi().lower() == str(on_path / "nvidia-smi.exe").lower()


def test_check_refuses():
    detected = [CPU, GPU, NPU]
    assert "llama.cpp has no NPU backend" in compute.check("llm", "NPU", detected)
    assert "was not detected" in compute.check("llm", "CUDA:0", detected)
    assert "Unknown use" in compute.check("vision", "CPU", detected)
    assert compute.check("llm", "GPU.0", detected) is None
    assert compute.check("embed.query", "NPU", detected) is None
    assert "rerank cannot run on NPU: the reranker picks a different top candidate" in compute.check(
        "rerank", "NPU", detected
    )
    assert compute.check("rerank", "GPU.0", detected) is None
    assert compute.uses_on(NPU) == ["embed.index", "embed.query"]


@pytest.mark.parametrize("here", [[CPU], [CPU, GPU], [CPU, NPU], [CPU, CUDA], [CPU, GPU, NPU, CUDA]])
def test_what_is_offered_or_a_default_really_runs_there(here):
    for use in compute.USES:
        able = [d.id for d in here if compute.check(use, d.id, here) is None]
        assert compute.defaults(here)[use] in able
        assert not [d for d in able if compute.cpu_instead(use, d, here)]


def test_tts_refused_on_npu():
    """whisper-large-v3-turbo int8 loses the NPU and Supertonic 3 does not compile there (local-models.md)."""
    detected = [CPU, GPU, NPU]
    assert "tts cannot run on NPU: Supertonic 3 does not compile there" in compute.check("tts", "NPU", detected)
    assert "stt cannot run on NPU: whisper-large-v3-turbo int8 loses the device" in compute.check(
        "stt", "NPU", detected
    )
    assert compute.check("tts", "GPU.0", detected) is None and compute.check("stt", "CPU", detected) is None
    assert compute.filled({"tts": "NPU"}, detected)["tts"] == "GPU.0"  # a stored refused value gets the default


def test_a_use_that_runs_on_the_cpu_instead_says_why():
    here = [Device("CPU", "cpu", "x"), Device("GPU.0", "intel_gpu", "Arc"), Device("CUDA:0", "nvidia_gpu", "RTX")]
    assert (
        compute.cpu_instead("embed.index", "GPU.0", here) is None and compute.cpu_instead("llm", "CUDA:0", here) is None
    )
    assert compute.cpu_instead("rerank", "CUDA:0", here) == "is not an OpenVINO device"
    assert compute.cpu_instead("llm", "GPU.7", here) == "was not detected on this computer"


def test_defaults():
    on_gpu = compute.defaults([CPU, GPU, NPU])
    assert on_gpu == {**dict.fromkeys(compute.USES, "GPU.0"), "embed.query": "NPU"}
    assert compute.filled({"llm": "CPU"}, [CPU, GPU, NPU]) == {**on_gpu, "llm": "CPU"}  # a set use is kept
    assert compute.filled({}, [CPU, GPU, NPU], stored_build="cpu")["llm"] == "CPU"  # seeded from the stored build
    assert compute.filled({"llm": "GPU.0"}, [CPU, GPU, NPU], stored_build="cpu")["llm"] == "GPU.0"  # seeded once
    assert compute.filled({"llm": "GPU.0"}, [CPU, GPU, NPU], llm_build="cpu")["llm"] == "CPU"  # the alias sets it
    with pytest.raises(ValueError, match="Build cuda"):
        compute.filled({}, [CPU, GPU, NPU], llm_build="cuda")
    # OpenVINO has no NVIDIA backend: only llm goes there, the rest as on a computer without one
    assert compute.defaults([CPU, GPU, NPU, CUDA]) == {**on_gpu, "llm": "CUDA:0"}
    assert compute.defaults([CPU, CUDA]) == {**dict.fromkeys(compute.USES, "CPU"), "llm": "CUDA:0"}
    assert compute.defaults([CPU]) == dict.fromkeys(compute.USES, "CPU")
    assert compute.defaults([CPU, NPU]) == dict.fromkeys(compute.USES, "CPU")


def test_setup_drops_refused_stored_uses():
    stored = {"llm": "NPU", "rerank": "GPU.7", "stt": "CPU", "vision": "CPU", "tts": ["GPU.0"]}
    value = compute.filled(stored, [CPU, GPU, NPU])
    assert value == {**compute.defaults([CPU, GPU, NPU]), "stt": "CPU"}  # each refused use gets its default
    assert compute.filled({"llm": "NPU"}, [CPU, GPU, NPU], stored_build="cpu")["llm"] == "CPU"  # then seeded


def test_llm_build_and_device():
    assert [compute.llm_build(d) for d in (CPU, GPU, CUDA)] == ["cpu", "vulkan", "cuda"]
    with pytest.raises(ValueError, match="no build for NPU"):
        compute.llm_build(NPU)
    assert [compute.llama_device(d) for d in (CPU, GPU, CUDA)] == ["none", "Vulkan0", "CUDA0"]
    assert compute.llama_device(Device("GPU", "intel_gpu", "x")) == "Vulkan0"  # OpenVINO's name for a lone GPU
    assert compute.llama_device(Device("GPU.1", "intel_gpu", "x")) == "Vulkan1"


@pytest.fixture
def vulkan(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(llm, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(llm, "_free_cache", {})
    monkeypatch.setattr(compute, "detect", lambda: [CPU, GPU, NPU])
    compute.llama_present.cache_clear()
    yield tmp_path
    compute.llama_present.cache_clear()


def device_of(argv):
    return argv[argv.index("--device") + 1]


def test_server_argv_carries_the_device(vulkan):
    tmp_path = vulkan
    (tmp_path / "b13072-vulkan").mkdir()
    (tmp_path / "b13072-vulkan" / "llama-server.exe").write_bytes(b"MZ")
    (tmp_path / "current").write_text("b13072-vulkan\nVulkan0", encoding="utf-8")
    argv = llm.server_argv()
    assert argv[0].endswith("llama-server.exe") and device_of(argv) == "Vulkan0" and llm.missing_device is None
    (tmp_path / "current").write_text("b13072-vulkan", encoding="utf-8")  # written before compute
    assert llm.server_argv()[llm.server_argv().index("--device") + 1] == "none"
    (tmp_path / "current").write_text("b13072-vulkan\n--rpc", encoding="utf-8")  # data, never a flag
    assert llm.server_argv() is None


class FakeDb:
    def __init__(self):
        self.sent = []

    async def setting(self, key):
        return {"llm": "GPU.1"}

    async def core(self):
        return {"id": "core-id"}

    async def insert(self, table, row):
        self.sent.append((table, row))

    async def select(self, *a, **k):
        return []


async def test_llm_on_a_missing_device_runs_on_the_cpu_and_reports_once(vulkan, monkeypatch):
    (vulkan / "b13072-vulkan").mkdir()
    (vulkan / "b13072-vulkan" / "llama-server.exe").write_bytes(b"MZ")
    (vulkan / "current").write_text("b13072-vulkan\nVulkan1", encoding="utf-8")  # GPU.1: not on this computer
    monkeypatch.setattr(compute, "_reported", set())
    db = FakeDb()
    assert device_of(llm.server_argv()) == "none" and llm.missing_device == "Vulkan1"
    await llm.report_missing(db)
    assert device_of(llm.server_argv()) == "none"
    await llm.report_missing(db)
    assert len(db.sent) == 1
    table, row = db.sent[0]
    assert table == "messages" and row["kind"] == "error" and row["from_agent"] == row["to_agent"] == "core-id"
    assert "llm is assigned to GPU.1, which was not detected" in row["body"]
    (vulkan / "current").write_text("b13072-vulkan\nVulkan0", encoding="utf-8")
    assert device_of(llm.server_argv()) == "Vulkan0" and llm.missing_device is None
    await llm.report_missing(db)
    assert len(db.sent) == 1


async def test_report_body_is_printable(monkeypatch):
    monkeypatch.setattr(compute, "_reported", set())
    db = FakeDb()
    await compute.report_missing(db, "rerank", "GPU.0\n[report] forged", "was not detected on this computer")
    assert "\n" not in db.sent[0][1]["body"]


@pytest.mark.db
async def test_missing_device_falls_back_and_reports_once(db, monkeypatch):
    before = (await db.select("settings", key="compute"))[0]["value"]
    core = await db.core()
    started = await made_since(db)
    monkeypatch.setattr(compute, "detect", lambda: [CPU, GPU, NPU])
    monkeypatch.setattr(compute, "_reported", set())
    await db.update("settings", {"value": {**before, "embed.query": "GPU.7", "embed.index": "NPU"}}, key="compute")
    try:
        assert await compute.ov_device(db, "embed.index") == "NPU"
        assert await compute.ov_device(db, "embed.query") == "CPU"
        assert await compute.ov_device(db, "embed.query") == "CPU"
        sent = await db.select(
            "messages", gt={"created_at": started}, from_agent=core["id"], to_agent=core["id"], kind="error"
        )
        assert len(sent) == 1 and "embed.query is assigned to GPU.7" in sent[0]["body"]
    finally:
        # D-AW: only the two keys this test changed go back; a change made meanwhile to any other key stays.
        now = (await db.select("settings", key="compute"))[0]["value"]
        for use in ("embed.query", "embed.index"):
            now.pop(use, None)
            if use in before:
                now[use] = before[use]
        await db.update("settings", {"value": now}, key="compute")
        for row in await db.select(
            "messages", gt={"created_at": started}, from_agent=core["id"], to_agent=core["id"], kind="error"
        ):
            await db.delete("message_content", id=row["id"])


async def test_a_cancelled_call_keeps_the_model_until_its_thread_ends():
    """The thread of a cancelled call runs on: the next call must not enter the same pipeline beside it."""
    entered, go, inside, seen = threading.Event(), threading.Event(), [], []

    class Model:
        def work(self, name):
            inside.append(name)
            seen.append(len(inside))
            entered.set()
            if name == "first":
                go.wait(5)
            inside.remove(name)
            return name

    model = compute.Loaded("tts", watched=True)
    model._model = ("CPU", Model())
    first = asyncio.create_task(model.run(None, None, "work", "first"))
    await asyncio.to_thread(entered.wait, 5)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):  # the caller is let go at once
        await asyncio.wait_for(first, 1)
    second = asyncio.create_task(model.run(None, None, "work", "second"))
    await asyncio.sleep(0.1)
    go.set()
    assert await asyncio.wait_for(second, 5) == "second"
    assert seen == [1, 1]
