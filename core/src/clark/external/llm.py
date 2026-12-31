"""The local model runtime: a pinned llama.cpp release installed under data/runtime/llama/."""

import ctypes
import hashlib
import logging
import re
import shutil
import subprocess
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from clark.common.runtime import DATA_ROOT
from clark.kernel import compute

log = logging.getLogger(__name__)

TAG = "b13072"
PORT = 56325
URL = f"http://127.0.0.1:{PORT}/v1"
MODELS_DIR = DATA_ROOT / "models"
RUNTIME_DIR = DATA_ROOT / "runtime" / "llama"
RELEASE_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{TAG}/"
DEVICE = re.compile(r"none|Vulkan\d+|CUDA\d+")  # llama-server --device names (compute.llama_device)

BUILDS: dict[str, list[tuple[str, str]]] = {
    "cpu": [("llama-b13072-bin-win-cpu-x64.zip", "858d8005cd941ff672af5d028ce9e41ee019e639c66e9939a00df0822f7c1437")],
    "vulkan": [
        ("llama-b13072-bin-win-vulkan-x64.zip", "604794e8f08bf7038cc3958090f863f41608d9d8583fb739daa12b983befc741")
    ],
    "sycl": [("llama-b13072-bin-win-sycl-x64.zip", "eb0a35e6ad4b45f5a7ea110304a9fc0c4a0b7cfed4bcb35d8f0160c93fb7b919")],
    "cuda": [
        ("llama-b13072-bin-win-cuda-12.4-x64.zip", "2f2eea458cce548a56e5b276f5f09610a23da6d82de7761fdadff80425e5edbf"),
        ("cudart-llama-bin-win-cuda-12.4-x64.zip", "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
    ],
}


def _download(url: str, path: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as out:
        shutil.copyfileobj(response, out)  # streamed to disk: the zips are hundreds of MB


def download_pinned(url: str, path: Path, sha256: str, fetch: Callable[[str, Path], None]) -> None:
    """`url` into `path`; ValueError when its SHA-256 is not the pinned one (the caller removes `path`)."""
    fetch(url, path)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != sha256:
            raise ValueError(f"{url.rsplit('/', 1)[1]} does not match its pinned SHA-256; not installing it.")


def _exe_in(folder: Path) -> Path | None:
    exe = folder / "llama-server.exe"  # at the zip root
    return exe if exe.is_file() else None


def _make_current(folder: Path, device: str) -> None:
    """One write: the supervisor never reads a build without its device."""
    (RUNTIME_DIR / "current").write_text(f"{folder.name}\n{device}", encoding="utf-8")


def install(kind: str, fetch: Callable[[str, Path], None] = _download, device: str = "none") -> Path:
    """Installs build `kind` (once) and makes it current, run with `--device device` (compute.llm, D-CH)."""
    if kind not in BUILDS:
        raise ValueError("The local runtime build must be cpu, vulkan, sycl or cuda.")
    if not DEVICE.fullmatch(device):
        raise ValueError(f"{device!r} is not a llama-server device name.")
    folder = RUNTIME_DIR / f"{TAG}-{kind}"
    if _exe_in(folder):
        _make_current(folder, device)
        return folder
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    temp = RUNTIME_DIR / f".{folder.name}.tmp"
    shutil.rmtree(temp, ignore_errors=True)
    try:
        for asset, digest in BUILDS[kind]:
            download = RUNTIME_DIR / f".{asset}.part"
            try:
                download_pinned(RELEASE_URL + asset, download, digest, fetch)
                with zipfile.ZipFile(download) as z:
                    z.extractall(temp)
            finally:
                download.unlink(missing_ok=True)
        shutil.rmtree(folder, ignore_errors=True)
        temp.rename(folder)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    _make_current(folder, device)
    return folder


def install_for(device: compute.Device, fetch: Callable[[str, Path], None] = _download) -> None:
    """The llama.cpp build for `device`, made current with its --device; the supervisor starts it at its next read."""
    install(compute.llm_build(device), fetch, compute.llama_device(device))


def _current() -> tuple[str, str] | None:
    """(build folder name, --device) from `current`; a file from before compute (no device line) means `none`."""
    current = RUNTIME_DIR / "current"
    if not current.is_file():
        return None
    name, _, device = current.read_text(encoding="utf-8").strip().partition("\n")
    device = device.strip() or "none"
    if name.strip() not in {f"{TAG}-{k}" for k in BUILDS} or not DEVICE.fullmatch(device):  # data, never a path
        return None
    return name.strip(), device


def server_exe() -> Path | None:
    current = _current()
    return _exe_in(RUNTIME_DIR / current[0]) if current else None


# Memory the other Clark processes keep for their own models (voice and memory, loaded): the router never plans on it.
# 4 GiB: all Clark processes were measured at 3200 MB in total (voice 2187 MB the largest), plus
# about 25 % headroom.
RESERVE_BYTES = 4 * 1024**3


def _gpu_free(device: str) -> int | None:
    """Free VRAM of `CUDA<n>` from nvidia-smi; None for any other device or when nvidia-smi gives no answer."""
    if not device.startswith("CUDA"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits", "-i", device[4:]],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
        return int(out.strip()) * 1024**2  # MiB
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _ram_free() -> int:
    class Status(ctypes.Structure):  # MEMORYSTATUSEX
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("load", ctypes.c_ulong),
            ("total", ctypes.c_ulonglong),
            ("avail", ctypes.c_ulonglong),
            ("page_total", ctypes.c_ulonglong),
            ("page_avail", ctypes.c_ulonglong),
            ("virt_total", ctypes.c_ulonglong),
            ("virt_avail", ctypes.c_ulonglong),
            ("ext", ctypes.c_ulonglong),
        ]

    status = Status(length=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # pyright: ignore[reportAttributeAccessIssue]
    return status.avail


def model_sizes() -> list[int]:
    return [p.stat().st_size for p in MODELS_DIR.glob("*.gguf")]


def models_max(free: int, sizes: list[int], reserve: int) -> int:
    """The largest k >= 1 such that the k largest models fit in `free - reserve`. Never 0: that means unlimited."""
    budget, k = free - reserve, 0
    for size in sorted(sizes, reverse=True):
        budget -= size
        if budget < 0:
            break
        k += 1
    return max(k, 1)


# device -> (free memory, reserve), read once per supervisor run: at its first `server_argv` the router is not running
# yet, so nothing of it is counted as used. `server_argv` is read on every supervisor tick and a changed argv restarts
# the router, so a reading that always moves (and shrinks once models are loaded) must not be taken again.
_free_cache: dict[str, tuple[int, int]] = {}


def _planned_max(device: str) -> int:
    if device not in _free_cache:
        # The reserve is the RAM of voice and memory: it comes off RAM, never off a GPU's free VRAM. Another GPU device
        # (Vulkan, SYCL) has no free-VRAM reading here, so it plans on free RAM too.
        gpu = _gpu_free(device)
        _free_cache[device] = (_ram_free(), RESERVE_BYTES) if gpu is None else (gpu, 0)
    free, reserve = _free_cache[device]
    return models_max(free, model_sizes(), reserve)


missing_device: str | None = None  # the stored --device of the last server_argv, when it was not on this computer


def server_argv() -> list[str] | None:
    """A stored device that is missing here (another computer, a driver gone) runs as `--device none`: the installed
    build on the CPU; `report_missing` tells Core."""
    global missing_device
    current, exe = _current(), server_exe()
    if current is None or exe is None:
        return None
    device = current[1]
    missing_device = None if compute.llama_present(device) else device
    MODELS_DIR.mkdir(parents=True, exist_ok=True)  # llama-server exits when the folder is missing
    device = "none" if missing_device else device
    return [
        str(exe),
        "--models-dir",
        str(MODELS_DIR),
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--jinja",
        "--no-webui",
        "--cors-origins",
        "localhost",
        "--device",
        device,
        # The router unloads its least recently used model at --models-max (the models that fit beside
        # voice and memory, never 0 = unlimited). Unlimited prompt cache and no read/write timeout (D-Z;
        # cpp-httplib treats a negative timeout as "wait forever"; the default is 3600 s).
        "--models-max",
        str(_planned_max(device)),
        "--cache-ram",
        "-1",
        "--timeout",
        "-1",
    ]


async def report_missing(db) -> None:
    """The supervisor's half of the llm fallback: `server_argv` ran llama-server with `--device none` because its
    device is missing; Core hears it once."""
    if missing_device is None:
        return
    try:
        want = await compute.assigned(db, "llm")
    except Exception:  # never costs the supervisor its process work; the next wake tries again
        log.exception("reading setting compute for the llm report failed")
        return
    await compute.report_missing(db, "llm", want, "was not detected on this computer")
