"""Silero VAD and the microphone constants the device app and `voice` share, with the VAD file's
pin and download (`python -m clark.device models`; setup on the Main Computer)."""

import hashlib
import shutil
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from clark.common.runtime import DATA_ROOT
from clark.common.wsl import SetupError

MODELS_DIR = DATA_ROOT / "runtime" / "voice-models"  # not data/models, which the llama-server router reads
VAD = "silero_vad.onnx"  # v6.3, 16 kHz
# tag v6.3; MIT
VAD_URL = (
    "https://raw.githubusercontent.com/snakers4/silero-vad/"
    "63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/src/silero_vad/data/silero_vad.onnx"
)
VAD_SHA256 = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"

RATE = 16000  # every microphone stream and every cloud stream
VAD_WINDOW = 512  # Silero's window at 16 kHz (32 ms), with 64 samples of context
VAD_CONTEXT = 64
VAD_THRESHOLD = 0.5  # Silero's default


def onnx_session(path: Path):
    import onnxruntime as ort  # here: a process without a VAD never loads it

    opts = ort.SessionOptions()
    opts.inter_op_num_threads, opts.intra_op_num_threads = 1, 1
    return ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])


class Vad:
    """Silero VAD, streaming: its state and the last 64 samples carry from window to window."""

    def __init__(self, path: Path):
        self._session = onnx_session(path)
        self.reset()

    def windows(self, pcm: bytes) -> Iterator[np.ndarray]:
        """The whole windows of float samples that 16 kHz s16le `pcm` completes, oldest first; the rest waits for the
        next call (or `reset`)."""
        self._pending = np.concatenate([self._pending, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768])
        while len(self._pending) >= VAD_WINDOW:
            window, self._pending = self._pending[:VAD_WINDOW], self._pending[VAD_WINDOW:]
            yield window

    def prob(self, window: np.ndarray) -> float:
        x = np.concatenate([self._context, window])[None, :]
        out, self._state = self._session.run(
            None, {"input": x, "state": self._state, "sr": np.array(RATE, dtype=np.int64)}
        )
        self._context = window[-VAD_CONTEXT:]
        return float(np.asarray(out).reshape(-1)[0])

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(VAD_CONTEXT, dtype=np.float32)
        self._pending = np.zeros(0, dtype=np.float32)  # samples not yet a whole window


def has_word(text: str) -> bool:
    return any(c.isalnum() for c in text)


def download(url: str, path: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as out:
        shutil.copyfileobj(response, out)  # streamed to disk: some voice files are hundreds of MB


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch_pinned(folder: Path, name: str, url: str, sha256: str, fetch: Callable[[str, Path], None] = download) -> None:
    """`folder / name` from `url` unless it is there with SHA-256 `sha256`. It goes to <file>.part first and takes the
    place of an older one only when its own SHA-256 is right. Raises SetupError."""
    path = folder / name
    if path.is_file() and _sha256(path) == sha256:
        return
    print(f"  {folder.name}/{name}: downloading", flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        fetch(url, part)
        if _sha256(part) != sha256:
            raise SetupError(f"{name} does not match its pinned SHA-256; not installing it.")
        part.replace(path)
    except OSError as e:
        raise SetupError(f"Could not download {name}: {e}") from None
    finally:
        part.unlink(missing_ok=True)


def fetch_model(fetch: Callable[[str, Path], None] = download) -> None:
    fetch_pinned(MODELS_DIR, VAD, VAD_URL, VAD_SHA256, fetch)
