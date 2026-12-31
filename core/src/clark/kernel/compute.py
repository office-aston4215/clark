"""Compute devices for local models (D-CH): what this computer has, and which device runs each use."""

import asyncio
import functools
import logging
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from clark.common.text import printable
from clark.common.wsl import SetupError, resolve_exe
from clark.kernel import proc

log = logging.getLogger(__name__)

Kind = Literal["cpu", "intel_gpu", "npu", "nvidia_gpu"]
ALL: set[str] = {"cpu", "intel_gpu", "npu", "nvidia_gpu"}
USES: dict[str, set[str]] = {
    "llm": {"cpu", "intel_gpu", "nvidia_gpu"},  # llama.cpp: no NPU backend
    "stt": {"cpu", "intel_gpu"},  # OpenVINO; the NPU fails (REASONS)
    "tts": {"cpu", "intel_gpu"},
    "embed.index": {"cpu", "intel_gpu", "npu"},
    "embed.query": {"cpu", "intel_gpu", "npu"},
    "rerank": {"cpu", "intel_gpu"},  # the NPU ranks wrongly as built (docs/research/local-models.md)
}
RUNTIMES = {"llm": "llama.cpp"}  # named in a refusal; the others run on OpenVINO
# Refusals whose reason is not a missing backend
REASONS = {  # measured in docs/research/local-models.md
    "rerank": "the reranker picks a different top candidate there than on CPU and GPU, so its ranking cannot be "
    "trusted",
    "stt": "whisper-large-v3-turbo int8 loses the device there (ZE_RESULT_ERROR_DEVICE_LOST)",
    "tts": "Supertonic 3 does not compile there (the compiler rejects its dynamic shapes)",
}
OPENVINO_KINDS = {"cpu", "intel_gpu", "npu"}
BUILD_KINDS = {"cpu": "cpu", "vulkan": "intel_gpu", "cuda": "nvidia_gpu"}  # llama.cpp build -> device kind


@dataclass(frozen=True)
class Device:
    id: str
    kind: Kind
    name: str


def _cpu_name() -> str:
    try:
        import winreg

        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        with key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        return platform.processor() or "CPU"


def _ov_core():
    import openvino  # here: a broken install costs only this probe

    return openvino.Core()


def _openvino() -> list[Device]:
    core = _ov_core()
    found = []
    for dev in core.available_devices:
        kind = "intel_gpu" if dev.startswith("GPU") else "npu" if dev.startswith("NPU") else None
        if kind:
            found.append(Device(dev, kind, str(core.get_property(dev, "FULL_DEVICE_NAME"))))
    return found


def _nvidia_smi() -> str | None:
    """An absolute nvidia-smi outside the repository and the current folder (PATH via resolve_exe), else only the
    driver's own install places."""
    try:
        return resolve_exe(["nvidia-smi"])[0]
    except SetupError:
        pass
    for exe in (
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
    ):
        if exe.is_file():
            return str(exe)
    return None


def _nvidia() -> list[Device]:
    if (exe := _nvidia_smi()) is None:
        return []
    out = subprocess.run(
        [exe, "--query-gpu=index,name", "--format=csv,noheader"], capture_output=True, text=True, check=True
    ).stdout
    found = []
    for line in out.splitlines():
        index, _, name = line.partition(",")
        if index.strip().isdigit():
            found.append(Device(f"CUDA:{index.strip()}", "nvidia_gpu", name.strip()))
    return found


def detect() -> list[Device]:
    """The CPU always; Intel GPUs and NPUs as OpenVINO names them; NVIDIA GPUs from nvidia-smi. A failing probe is
    logged and skipped."""
    found = [Device("CPU", "cpu", _cpu_name())]
    for probe in (_openvino, _nvidia):
        try:
            found += probe()
        except Exception:
            log.exception("compute probe %s failed; its devices are not listed", probe.__name__.strip("_"))
    return found


def uses_on(device: Device) -> list[str]:
    return [use for use, kinds in USES.items() if device.kind in kinds]


def check(use: str, device_id: str, detected: list[Device]) -> str | None:
    """Why `use` cannot be assigned to `device_id`, or None when it can."""
    if use not in USES:
        return f"Unknown use '{use}'. Uses: {', '.join(USES)}."
    device = next((d for d in detected if d.id == device_id), None)
    if device is None:
        return (
            f"Device '{device_id}' was not detected on this computer. "
            f"Detected: {', '.join(d.id for d in detected)} (see Settings → Local models)."
        )
    if device.kind not in USES[use]:
        if use in REASONS:
            return f"{use} cannot run on {device_id}: {REASONS[use]}."
        runtime = RUNTIMES.get(use, "OpenVINO")
        return f"{use} cannot run on {device_id}: {runtime} has no {device.kind.upper()} backend."
    return None


def defaults(detected: list[Device]) -> dict[str, str]:
    """llm on an NVIDIA GPU if there is one; else, and for every other use, an Intel GPU, with embed.query on the NPU
    when there is one (it keeps the GPU free); else the CPU. rerank on the Intel GPU is the measured pick
    under a voice-like load: 486 ms p50 against 4820 ms on the CPU (docs/research/memory-eval.md, 2026-12-13)."""
    first: dict[str, str | None] = {kind: next((d.id for d in detected if d.kind == kind), None) for kind in ALL}
    out = {
        use: next((v for k in ("nvidia_gpu", "intel_gpu") if (v := first[k]) and k in kinds), "CPU")
        for use, kinds in USES.items()
    }
    npu = first["npu"]
    if first["intel_gpu"] and npu:
        out["embed.query"] = npu
    return out


def device_for_build(build: str, detected: list[Device]) -> str | None:
    """The first detected device a llama.cpp build kind runs on (sycl counts as an Intel GPU)."""
    kind = "intel_gpu" if build == "sycl" else BUILD_KINDS.get(build)
    return next((d.id for d in detected if d.kind == kind), None)


def filled(
    current: dict, detected: list[Device], stored_build: str | None = None, llm_build: str | None = None
) -> dict[str, str]:
    """Setup's value of setting `compute`: `llm_build` (an alias) sets llm; an unset llm is seeded from the build kind
    an earlier setup stored; a kept use must pass `check` here, else it gets its default like every unset use."""
    out = {
        use: device
        for use, device in current.items()
        if isinstance(device, str) and check(use, device, detected) is None
    }
    if llm_build:
        if (device := device_for_build(llm_build, detected)) is None:
            raise ValueError(f"Build {llm_build}: no device for that build was detected (see Settings → Local models).")
        out["llm"] = device
    elif "llm" not in out and stored_build and (device := device_for_build(stored_build, detected)):
        out["llm"] = device
    return {**defaults(detected), **out}


def llm_build(device: Device) -> str:
    builds = {v: k for k, v in BUILD_KINDS.items()}
    if device.kind not in builds:
        raise ValueError(f"llama.cpp has no build for {device.id} ({device.kind}).")
    return builds[device.kind]


def llama_device(device: Device) -> str:
    """llama-server's --device name. ponytail: GPU.N -> VulkanN and CUDA:i -> CUDAi assume the same order in both
    enumerations (Vulkan's loader order, CUDA's fastest-first unless CUDA_DEVICE_ORDER=PCI_BUS_ID, nvidia-smi's PCI
    order); match by --list-devices description if a machine with several GPUs disagrees."""
    if device.kind == "cpu":
        return "none"
    index = re.search(r"\d+$", device.id)
    number = index.group() if index else "0"
    return f"CUDA{number}" if device.kind == "nvidia_gpu" else f"Vulkan{number}"


@functools.cache
def llama_present(device: str) -> bool:
    """Whether llama-server's --device `device` is on this computer. ponytail: detected once per process (the
    supervisor asks at every wake); a device lost while it runs is seen at the next supervisor start."""
    return device == "none" or device in {llama_device(d) for d in detect() if d.kind in ("intel_gpu", "nvidia_gpu")}


async def assigned(db, use: str) -> str:
    return (await db.setting("compute")).get(use, "CPU")


_reported: set[tuple[str, str]] = set()  # (use, device) reported by this process


async def report_missing(db, use: str, want: str, why: str) -> None:
    """One error report to Core per (use, device) per process (D-R). No Agent of its own: Core's error to itself, as
    for Core's own task. A failed write is logged and tried again at the next call; the caller never stops for it."""
    if (use, want) in _reported:
        return
    body = (
        f"Local model use {use} is assigned to {printable(want, newlines=False)}, which {why}; it runs on the CPU "
        f"instead. Change it on Settings → Local models in the Clark app."
    )
    try:
        await proc.core_error(db, body)
        _reported.add((use, want))
    except Exception:
        log.exception("reporting the missing compute device for %s failed", use)


def cpu_instead(use: str, want: str, detected: list[Device]) -> str | None:
    """Why `use` runs on the CPU although `want` is assigned to it; None when it runs on `want`."""
    device = next((d for d in detected if d.id == want), None)
    if device is None:
        return "was not detected on this computer"
    return None if use == "llm" or device.kind in OPENVINO_KINDS else "is not an OpenVINO device"


async def ov_device(db, use: str) -> str:
    """The OpenVINO device to load `use` on. An assigned device that is missing now (or is not an OpenVINO device)
    means the CPU, reported to Core once (D-R); the process never stops for it."""
    want = await assigned(db, use)
    if (why := cpu_instead(use, want, await asyncio.to_thread(detect))) is None:
        return want
    await report_missing(db, use, want, why)
    return "CPU"


class ModelsMissing(Exception):
    def __init__(self, folder: Path):
        super().__init__(f"Local model {folder} is missing. Run setup (the Clark app's setup screens) first.")


class Loaded:
    """One use's model on its assigned device, loaded on first use and loaded again when setting `compute` changes.
    The lock covers loading and every call: an OpenVINO pipeline holds one infer request and must not run twice at once,
    and only one model of the use is ever built; the old one goes before the new one is built.
    `watched`: the process watches setting `compute` and calls `load` on a change, so a call never reads the setting
    (the hosted database stays off `voice`'s latency path); otherwise every call reads it."""

    def __init__(self, use: str, *, watched: bool = False):
        self.use, self.watched, self._lock = use, watched, asyncio.Lock()
        self._model: tuple[str, object] | None = None  # (assigned device, model)
        self._left: asyncio.Future | None = None  # the work of a cancelled caller, which its thread still does

    async def _thread(self, work, *args):
        """In a thread, under the lock. A cancel frees the caller at once but not the thread: the next one under the
        lock waits for it (`_idle`)."""
        self._left = asyncio.ensure_future(asyncio.to_thread(work, *args))
        result = await asyncio.shield(self._left)
        self._left = None
        return result

    async def _idle(self) -> None:
        if self._left is not None:
            await asyncio.wait([self._left])
            self._left = None

    async def _ready(self, db, make, check: bool = True) -> object:
        if not check and self._model is not None:
            return self._model[1]
        want = await assigned(db, self.use)
        if self._model is None or self._model[0] != want:
            self._model = None
            device = await ov_device(db, self.use)  # a missing device means the CPU, reported once
            self._model = (want, await self._thread(make, device))
        return self._model[1]

    async def load(self, db, make) -> None:
        async with self._lock:
            await self._idle()
            await self._ready(db, make)

    async def run(self, db, make, method: str, *args):
        async with self._lock:
            await self._idle()
            model = await self._ready(db, make, check=not self.watched)
            return await self._thread(getattr(model, method), *args)
