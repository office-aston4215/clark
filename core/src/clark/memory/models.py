"""The local memory models (D-CI): bge-m3 embeddings and bge-reranker-v2-m3, OpenVINO IR exported by setup
(D-CJ) into data/runtime/memory-models/. `MODELS` holds them for the memory process, on the
devices setting `compute` assigns to "embed.query", "embed.index" and "rerank"."""

import asyncio
import functools
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np

from clark.common.runtime import DATA_ROOT
from clark.kernel import compute

MODELS_DIR = DATA_ROOT / "runtime" / "memory-models"
CACHE_DIR = MODELS_DIR / "compile-cache"  # GPU and NPU compile once, not on every start
EMBEDDER = "bge-m3-int8"
RERANKER = "reranker-int8"
MAX_TOKENS = 8192  # both models' own position limit (model_max_length)
BATCH = 32  # texts per embedding call: bounds device memory per call, not how many texts a caller may pass
# A text's token count is rounded up to these: on the GPU a call then meets a shape it made before, which is worth the
# padding (16, 32 and 64 measured); the CPU pays little for a new shape and more for padding.
GPU_LENGTH_STEP, CPU_LENGTH_STEP = 64, 8
# The NPU compiles fixed shapes only: batch 1, padded to these lengths (the measured shapes,
# docs/research/local-models.md). A longer text is embedded whole on the CPU instead, never truncated.
NPU_QUERY_TOKENS = 64
NPU_PASSAGE_TOKENS = 512
SHORT_TOKENS = 64  # the reranker's short texts: memories (eval set max 48 tokens), apart from document chunks


def _folder(name: str) -> Path:
    folder = MODELS_DIR / name
    if not folder.is_dir():
        raise compute.ModelsMissing(folder)
    return folder


def _is_npu(device: str) -> bool:
    return device.split(".")[0] == "NPU"


def _props(device: str) -> dict:
    return {} if device == "CPU" else {"CACHE_DIR": str(CACHE_DIR)}  # a CPU cache costs 1 GB and saves little


class _Padded:
    """A model on the CPU or the GPU, called with few input shapes. The GPU makes kernels for each new shape (0.2 s for
    an embedding), and genai's pipelines pad a call to its longest text exactly, so nearly every search paid. Here the
    texts go in groups of one length, rounded up to `_step`. `embed_*` and `rerank` answer as genai's pipelines do:
    bge-m3's vector is the first token's, normalized; a rerank score is the logit's sigmoid."""

    def __init__(self, folder: Path, device: str, tokenizer):
        import openvino as ov

        # by path: a model changed in memory got another cache key at each start, so the GPU compiled it every time
        self._request = (
            ov.Core().compile_model(folder / "openvino_model.xml", device, _props(device)).create_infer_request()
        )
        self._tokenizer, self._pad = tokenizer, tokenizer.get_pad_token_id()
        self._step = CPU_LENGTH_STEP if device == "CPU" else GPU_LENGTH_STEP

    def _rows(self, *texts: list[str]) -> np.ndarray:
        """The model's answer per text, the first token's when it has one per token."""
        encoded = self._tokenizer.encode(*texts, max_length=MAX_TOKENS, truncation=True)
        ids, mask = encoded.input_ids.data, encoded.attention_mask.data  # padded on the right to the longest
        lengths = np.minimum(-(-mask.sum(axis=1) // self._step) * self._step, MAX_TOKENS)
        out = None
        for length in np.unique(lengths):
            group = np.flatnonzero(lengths == length)
            fill = ((0, 0), (0, max(0, int(length) - ids.shape[1])))
            answer = self._request.infer(
                {
                    "input_ids": np.pad(ids[group, :length], fill, constant_values=self._pad),
                    "attention_mask": np.pad(mask[group, :length], fill),
                }
            )[0]
            answer = answer[:, 0] if answer.ndim == 3 else answer
            out = np.empty((len(ids), answer.shape[1]), answer.dtype) if out is None else out
            out[group] = answer
        assert out is not None  # no caller sends an empty list
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        rows = self._rows(texts)
        return (rows / np.linalg.norm(rows, axis=1, keepdims=True)).tolist()

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def rerank(self, query: str, texts: list[str]) -> list[tuple[int, float]]:
        return list(enumerate((1 / (1 + np.exp(-self._rows([query], texts)[:, 0]))).tolist()))


def _pipeline(folder: Path, device: str, max_length: int):
    if not _is_npu(device):
        return _Padded(folder, device, _tokenizer(folder))
    import openvino_genai as g  # here: a process that never embeds does not load OpenVINO

    cfg = g.TextEmbeddingPipeline.Config()
    cfg.pooling_type = g.TextEmbeddingPipeline.PoolingType.CLS
    cfg.normalize = True
    cfg.max_length = max_length
    cfg.batch_size, cfg.pad_to_max_length = 1, True
    return g.TextEmbeddingPipeline(folder, device, cfg, **_props(device))


@functools.cache
def _tokenizer(folder: Path):
    import openvino_genai as g

    return g.Tokenizer(folder)


def _tokens(folder: Path, text: str) -> int:
    """The text's token count with special tokens, untruncated."""
    return _tokenizer(folder).encode(text).input_ids.shape[1]


class Embedder:
    """Pipelines are made on first use: on the NPU one per fixed length, plus a CPU one for longer texts."""

    def __init__(self, folder: Path, device: str, pipes: dict[tuple[str, int], Any] | None = None):
        self._folder, self._device = folder, device
        self._pipes = {} if pipes is None else pipes  # (device, max_length) -> openvino_genai TextEmbeddingPipeline

    def _pipe(self, device: str, max_length: int):
        key = (device, max_length)
        if key not in self._pipes:
            self._pipes[key] = _pipeline(self._folder, device, max_length)
        return self._pipes[key]

    def _whole(self):
        """The pipeline for any length: the device's own, or the CPU's when the device is the NPU."""
        return self._pipe("CPU" if _is_npu(self._device) else self._device, MAX_TOKENS)

    def _for(self, text: str, length: int):
        """The NPU's pipeline of `length` when the text fits it, else the one for any length."""
        fits = _is_npu(self._device) and _tokens(self._folder, text) <= length
        return self._pipe(self._device, length) if fits else self._whole()

    def query(self, text: str) -> list[float]:
        return list(self._for(text, NPU_QUERY_TOKENS).embed_query(text))  # bge-m3 takes no query prefix

    def passages(self, texts: list[str]) -> list[list[float]]:
        if _is_npu(self._device):
            return [list(self._for(t, NPU_PASSAGE_TOKENS).embed_documents([t])[0]) for t in texts]
        return [
            list(v) for i in range(0, len(texts), BATCH) for v in self._whole().embed_documents(texts[i : i + BATCH])
        ]


class Reranker:
    def __init__(self, folder: Path, device: str):
        import openvino_genai as g

        self._folder = folder
        self._pipe = _Padded(folder, device, g.Tokenizer(folder, add_second_input=True))

    def scores(self, query: str, texts: list[str]) -> list[float]:
        """One relevance score per text, in the order of `texts`. Texts of at most SHORT_TOKENS and longer ones go in
        separate calls: a call pads every text to its longest, so one document chunk made 20 memories cost 11 times
        as much (docs/research/memory-eval.md, 2026-12-11)."""
        out = [0.0] * len(texts)
        short = [_tokens(self._folder, t) <= SHORT_TOKENS for t in texts]
        for group in ([i for i in range(len(texts)) if short[i]], [i for i in range(len(texts)) if not short[i]]):
            if group:
                for index, score in self._pipe.rerank(query, [texts[i] for i in group]):
                    out[group[index]] = score
        return out


def require_embedder() -> None:
    """Raises compute.ModelsMissing unless the embedding model's folder is there (no model is loaded)."""
    _folder(EMBEDDER)


def embedder(device: str, pipes: dict[tuple[str, int], Any] | None = None) -> Embedder:
    return Embedder(_folder(EMBEDDER), device, pipes)


def reranker(device: str) -> Reranker:
    if _is_npu(device):  # compute.check refuses it too; this guards a setting written around that check
        raise ValueError("The reranker does not run on the NPU: its ranking there differs from CPU and GPU.")
    return Reranker(_folder(RERANKER), device)


QUERY, INDEX = "embed.query", "embed.index"


class Models:
    """The memory process's models, each loaded once: one bge-m3 for query and index embeddings, one reranker. The two
    embedding uses may sit on different devices; their embedders share one pipeline table, so a pipeline both need (a
    CPU one, also an NPU embedder's pipeline for long texts) is built once, and one that no use needs after a change
    of setting `compute` is dropped. One embedding call at a time (an OpenVINO pipeline runs one request), and index
    work takes the lock a BATCH at a time: the lock is first come, first served, so a query waits for the batch that
    runs, not for the rest of the indexing."""

    def __init__(self):
        self._pipes: dict[tuple[str, int], Any] = {}
        self._devices: dict[str, tuple[str, str]] = {}  # use -> (assigned device, OpenVINO device)
        self._embedding = asyncio.Lock()
        self._rerank = compute.Loaded("rerank")

    async def _embedder(self, db, use: str) -> Embedder:
        """Called holding the lock: the pipeline table changes only under it."""
        want = await compute.assigned(db, use)
        if self._devices.get(use, ("",))[0] != want:
            self._devices[use] = (want, await compute.ov_device(db, use))
            kept = {d for _, d in self._devices.values()} | {"CPU" for _, d in self._devices.values() if _is_npu(d)}
            for key in [k for k in self._pipes if k[0] not in kept]:
                del self._pipes[key]
        return embedder(self._devices[use][1], self._pipes)

    async def query(self, db, text: str) -> list[float]:
        async with self._embedding:  # one turn of the lock: a query never queues twice
            model = await self._embedder(db, QUERY)
            return await asyncio.to_thread(model.query, text)

    async def passages(self, db, texts: list[str], wait: Callable[[], Awaitable[None]]) -> list[list[float]]:
        """Index embeddings. On a GPU `wait` (a voice conversation's end) is awaited before each batch, holding
        nothing. ponytail: an index call keeps the device it started with; a change of `compute` meanwhile can build
        that device's pipeline again, dropped at the next change."""
        async with self._embedding:
            model = await self._embedder(db, INDEX)
        gpu = self._devices[INDEX][1].startswith("GPU")
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            if gpu:
                await wait()
            async with self._embedding:
                out += await asyncio.to_thread(model.passages, texts[i : i + BATCH])
        return out

    async def rerank(self, db, query: str, texts: list[str]) -> list[float]:
        return await self._rerank.run(db, reranker, "scores", query, texts)


MODELS = Models()
