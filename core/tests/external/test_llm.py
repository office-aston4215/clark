import hashlib
import io
import zipfile

import pytest

from clark.common import config as cfg
from clark.external import llm
from clark.external.llm import BUILDS, install, server_argv, server_exe


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("llama-server.exe", b"MZ")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def no_free_reading(monkeypatch):
    """The free memory is read once per process: no test sees another's reading."""
    monkeypatch.setattr(llm, "_free_cache", {})


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "RUNTIME_DIR", tmp_path / "llama")
    monkeypatch.setattr(llm, "_ram_free", lambda: 1)
    return tmp_path / "llama"


def _fake(monkeypatch, calls=None):
    data = _zip()
    monkeypatch.setitem(BUILDS, "cpu", [("llama-b13072-bin-win-cpu-x64.zip", hashlib.sha256(data).hexdigest())])

    def fetch(url, path):
        if calls is not None:
            calls.append(url)
        path.write_bytes(data)

    return fetch


def test_install_extracts_and_marks_current(runtime, monkeypatch):
    monkeypatch.setattr(llm, "MODELS_DIR", runtime.parent / "models")
    folder = install("cpu", fetch=_fake(monkeypatch))
    assert folder.name == "b13072-cpu" and (folder / "llama-server.exe").exists()
    assert server_argv() == [
        str(folder / "llama-server.exe"),
        "--models-dir",
        str(runtime.parent / "models"),
        "--host",
        "127.0.0.1",
        "--port",
        "56325",
        "--jinja",
        "--no-webui",
        "--cors-origins",
        "localhost",
        "--device",
        "none",
        "--models-max",
        "1",
        "--cache-ram",
        "-1",
        "--timeout",
        "-1",
    ]
    assert (runtime.parent / "models").is_dir()  # created: llama-server exits without it


def test_models_max_counts_largest_that_fit():
    gb = 10**9
    assert llm.models_max(10 * gb, [5 * gb, 4 * gb, 3 * gb], 2 * gb) == 1
    assert llm.models_max(13 * gb, [3 * gb, 5 * gb, 4 * gb], 2 * gb) == 2
    assert llm.models_max(1, [5 * gb], 2 * gb) == 1  # nothing fits: never 0, which means unlimited
    assert llm.models_max(100 * gb, [], 2 * gb) == 1


def test_server_argv_uses_computed_max(runtime, monkeypatch):
    gb = 10**9
    monkeypatch.setattr(llm, "MODELS_DIR", runtime.parent / "models")
    monkeypatch.setattr(llm, "model_sizes", lambda: [5 * gb, 4 * gb, 3 * gb])
    monkeypatch.setattr(llm, "RESERVE_BYTES", 2 * gb)
    monkeypatch.setattr(llm, "_ram_free", lambda: 13 * gb)
    install("cpu", fetch=_fake(monkeypatch))
    argv = server_argv()
    assert argv[argv.index("--models-max") + 1] == "2"
    monkeypatch.setattr(llm, "_ram_free", lambda: 1 * gb)  # free memory moves: the argv must not (no restarts)
    assert server_argv() == argv


def test_gpu_router_is_not_reduced_by_the_ram_reserve(monkeypatch):
    gb = 10**9
    monkeypatch.setattr(llm, "model_sizes", lambda: [5 * gb, 4 * gb, 3 * gb])
    monkeypatch.setattr(llm, "RESERVE_BYTES", 2 * gb)
    monkeypatch.setattr(llm, "_gpu_free", lambda device: 12 * gb)
    monkeypatch.setattr(llm, "_ram_free", lambda: 12 * gb)
    assert llm._planned_max("CUDA0") == 3  # all three fit in VRAM; the RAM reserve is not VRAM
    llm._free_cache.clear()
    monkeypatch.setattr(llm, "_gpu_free", lambda device: None)  # no nvidia-smi: the RAM path keeps the reserve
    assert llm._planned_max("CUDA0") == 2


def test_free_memory_is_read_once_not_when_a_model_is_added(monkeypatch):
    gb = 10**9
    sizes = [5 * gb, 4 * gb]
    monkeypatch.setattr(llm, "model_sizes", lambda: sizes)
    monkeypatch.setattr(llm, "RESERVE_BYTES", 2 * gb)
    monkeypatch.setattr(llm, "_ram_free", lambda: 13 * gb)
    assert llm._planned_max("none") == 2
    monkeypatch.setattr(llm, "_ram_free", lambda: 3 * gb)  # loaded models now hold the memory
    sizes.append(3 * gb)  # a model is added while the router runs
    assert llm._planned_max("none") == 2  # still planned from the reading taken before it ran


@pytest.mark.parametrize("value", ["../evil", "b13072-rocm", "b13072-cpu/.."])
def test_current_outside_the_builds_is_ignored(runtime, value):
    (runtime / "b13072-rocm").mkdir(parents=True)
    (runtime / "b13072-rocm" / "llama-server.exe").write_bytes(b"MZ")
    (runtime / "current").write_text(value, encoding="utf-8")
    assert server_exe() is None


def test_install_streams_to_file(runtime, monkeypatch):
    data, paths = _zip(), []
    monkeypatch.setitem(BUILDS, "cpu", [("llama-b13072-bin-win-cpu-x64.zip", hashlib.sha256(data).hexdigest())])

    def fetch(url, path):
        assert path.parent == runtime  # a temp file in the runtime folder, not memory
        paths.append(path)
        path.write_bytes(data)

    folder = install("cpu", fetch=fetch)
    assert (folder / "llama-server.exe").read_bytes() == b"MZ"
    assert not paths[0].exists()  # the download is removed once extracted
    assert sorted(p.name for p in runtime.iterdir()) == ["b13072-cpu", "current"]


def test_install_is_skipped_when_present(runtime, monkeypatch):
    calls: list[str] = []
    fetch = _fake(monkeypatch, calls)
    install("cpu", fetch=fetch)
    install("cpu", fetch=fetch)
    assert len(calls) == 1
    assert calls[0] == "https://github.com/ggml-org/llama.cpp/releases/download/b13072/llama-b13072-bin-win-cpu-x64.zip"


def test_install_rejects_bad_digest(runtime):
    with pytest.raises(ValueError, match="llama-b13072-bin-win-cpu-x64.zip"):
        install("cpu", fetch=lambda url, path: path.write_bytes(b"not the zip"))
    assert server_exe() is None
    assert not runtime.exists() or not any(runtime.iterdir())


def test_unknown_kind_rejected():
    with pytest.raises(ValueError, match="cpu, vulkan, sycl or cuda"):
        install("rocm")


def test_config_drops_llm_build(tmp_path, monkeypatch):
    """compute.llm (D-CH) replaced it: a stored build kind is read once by setup, then no longer written."""
    store: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(cfg, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cfg.keyring, "set_password", lambda s, n, v: store.__setitem__((s, n), v))
    monkeypatch.setattr(cfg.keyring, "get_password", lambda s, n: store.get((s, n)))
    (tmp_path / "config.json").write_text(
        '{"mode": "local", "api_url": "a", "auth_url": "b", "llm_build": "vulkan"}', encoding="utf-8"
    )
    assert cfg.stored_public()["llm_build"] == "vulkan"
    cfg.Config.load().save()
    assert "llm_build" not in cfg.stored_public()


def test_cuda_installs_both_assets_in_one_folder(runtime, monkeypatch):
    zips = {}
    for asset, name in (
        ("llama-b13072-bin-win-cuda-12.4-x64.zip", "llama-server.exe"),
        ("cudart-llama-bin-win-cuda-12.4-x64.zip", "cudart64_12.dll"),
    ):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, b"x")
        zips[asset] = buf.getvalue()
    monkeypatch.setitem(BUILDS, "cuda", [(a, hashlib.sha256(d).hexdigest()) for a, d in zips.items()])
    folder = install("cuda", fetch=lambda url, path: path.write_bytes(zips[url.rsplit("/", 1)[1]]))
    assert folder.name == "b13072-cuda"
    assert (folder / "llama-server.exe").exists() and (folder / "cudart64_12.dll").exists()
