"""The local memory models. Skipped until setup has exported them; CLARK_TEST_MEMORY_MODELS (tests
only) may name another folder holding bge-m3-int8 and reranker-int8, such as an evaluation's copy."""

import asyncio
import functools
import math
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import numpy as np
import pytest

from clark.kernel import compute
from clark.memory import models

FOLDER = Path(os.environ.get("CLARK_TEST_MEMORY_MODELS", models.MODELS_DIR))
present = pytest.mark.skipif(
    not all((FOLDER / name).is_dir() for name in (models.EMBEDDER, models.RERANKER)),
    reason=f"memory models not in {FOLDER} (setup)",
)


@pytest.fixture
def folder(monkeypatch, tmp_path_factory):
    monkeypatch.setattr(models, "MODELS_DIR", FOLDER)
    monkeypatch.setattr(models, "CACHE_DIR", tmp_path_factory.getbasetemp() / "compile-cache")  # not in FOLDER


class FakePipe:
    calls: ClassVar[list] = []

    def __init__(self, folder, device, max_length):
        self.key = (device, max_length)

    def embed_query(self, text):
        FakePipe.calls.append((*self.key, 1))
        return [0.0]

    def embed_documents(self, texts):
        FakePipe.calls.append((*self.key, len(texts)))
        return [[0.0]] * len(texts)


def test_npu_fixed_shapes_send_long_texts_to_cpu(monkeypatch):
    monkeypatch.setattr(models, "_pipeline", FakePipe)
    monkeypatch.setattr(models, "_tokens", lambda folder, text: len(text.split()) + 2)  # with CLS and SEP
    FakePipe.calls = []
    emb = models.Embedder(Path("bge"), "NPU")
    emb.query("w " * 62)
    emb.query("w " * 63)
    emb.passages(["short", "w " * 600, "w " * 510])
    assert FakePipe.calls == [("NPU", 64, 1), ("CPU", 8192, 1), ("NPU", 512, 1), ("CPU", 8192, 1), ("NPU", 512, 1)]
    FakePipe.calls = []
    models.Embedder(Path("bge"), "GPU").passages(["a"] * 40)
    assert FakePipe.calls == [("GPU", 8192, 32), ("GPU", 8192, 8)]  # no token counting off the NPU


def test_reranker_refuses_npu():
    with pytest.raises(ValueError, match="NPU"):
        models.reranker("NPU")


def _has_npu() -> bool:
    import openvino

    return "NPU" in openvino.Core().available_devices


@present
def test_npu_embeds_like_cpu(folder):
    if not _has_npu():
        pytest.skip("no NPU on this computer")
    npu = models.embedder("NPU")
    long_text = "Mina moved to Busan last month and started a new job. " * 60  # over 512 tokens: the CPU path
    for a, b in (
        (npu.query("Where does Mina live now?"), _embedder().query("Where does Mina live now?")),
        *zip(
            npu.passages(["Mina moved to Busan.", long_text]),
            _embedder().passages(["Mina moved to Busan.", long_text]),
            strict=True,
        ),
    ):
        assert _cos(a, b) > 0.99


@functools.cache
def _embedder():
    return models.embedder("CPU")


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))  # both normalized


@present
def test_query_vector_is_normalized(folder):
    v = _embedder().query("Where does Mina live now?")
    assert len(v) == 1024
    assert abs(math.sqrt(sum(x * x for x in v)) - 1.0) < 1e-3


@present
def test_same_meaning_across_languages(folder):
    ko, en, other = _embedder().passages(
        [
            "민아는 지난달 부산으로 이사했다.",
            "Mina moved to Busan last month.",
            "The printer on floor 3 is out of toner.",
        ]
    )
    assert _cos(ko, en) > _cos(ko, other)
    assert _cos(ko, en) > _cos(en, other)


@present
def test_reranker_puts_relevant_text_first(folder):
    texts = ["Bananas are yellow.", "Paris is the capital of France.", "Berlin is in Germany."]
    scores = models.reranker("CPU").scores("What is the capital of France?", texts)
    assert len(scores) == 3
    assert max(range(3), key=scores.__getitem__) == 1


class FakeModel:
    """Tokenizer and infer request in one: a word is a token, its id the word's length, and a text's answer the sum of
    its ids, which a wrong order, a lost token or padding taken for text would change."""

    def __init__(self):
        self.shapes = []

    def encode(self, *texts, max_length, truncation):
        words = [t.split()[:max_length] for t in texts[-1]]
        ids = np.ones((len(words), max(map(len, words))), "i8")
        mask = np.zeros_like(ids)
        for i, w in enumerate(words):
            ids[i, : len(w)], mask[i, : len(w)] = [len(x) for x in w], 1
        return SimpleNamespace(input_ids=SimpleNamespace(data=ids), attention_mask=SimpleNamespace(data=mask))

    def infer(self, inputs):
        ids, mask = inputs["input_ids"], inputs["attention_mask"]
        assert (ids[mask == 0] == 1).all()
        self.shapes.append(ids.shape)
        return [(ids * mask).sum(axis=1, keepdims=True).astype("f4")]


def test_calls_have_few_shapes_and_answers_keep_the_order(monkeypatch):
    monkeypatch.setattr(models, "MAX_TOKENS", 100)
    p = object.__new__(models._Padded)
    p._tokenizer = p._request = fake = FakeModel()
    p._pad, p._step = 1, 32
    lengths = [5, 70, 32, 33, 1, 99, 400]
    texts = [" ".join(["abc"] * n) for n in lengths]
    assert p._rows(texts)[:, 0].tolist() == [3 * min(n, 100) for n in lengths]
    assert {length for _, length in fake.shapes} == {32, 64, 96, 100}
    before = set(fake.shapes)
    p._rows([" ".join(["abc"] * n) for n in (7, 65, 30, 40, 2, 97, 98)])  # other texts, the same shapes
    assert set(fake.shapes) == before


@present
def test_a_text_scores_the_same_beside_longer_ones(folder):
    long_text = "The printer on floor 3 is out of toner again. " * 20
    alone, beside = (
        _embedder().passages(["Mina moved to Busan."])[0],
        _embedder().passages([long_text, "Mina moved to Busan."])[1],
    )
    assert _cos(alone, beside) > 0.999
    r = models.reranker("CPU")
    q, a = "Where does Mina live?", "Mina moved to Busan."
    assert r.scores(q, [a]) == pytest.approx([r.scores(q, [long_text, a, "Bananas are yellow."])[1]], abs=0.05)


def test_missing_folder_names_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS_DIR", tmp_path)
    for load in (models.embedder, models.reranker):
        with pytest.raises(compute.ModelsMissing, match=r"Run setup \(the Clark app"):
            load("CPU")


class FakeRerank:
    """Records each call; answers in reverse input order, as a pipeline sorting by score may."""

    def __init__(self):
        self.calls = []

    def rerank(self, query, texts):
        self.calls.append(list(texts))
        return [(i, _score(texts[i])) for i in reversed(range(len(texts)))]


def _score(text: str) -> float:
    return float(len(text))


@pytest.fixture
def split(monkeypatch):
    monkeypatch.setattr(models, "_tokens", lambda folder, text: len(text.split()))  # a word is a token here
    r = object.__new__(models.Reranker)
    r._folder, r._pipe = Path("unused"), FakeRerank()
    return r


SHORT_A, SHORT_B = "a b", "c d e"
LONG_A, LONG_B = "w " * 100, "x " * 200  # over SHORT_TOKENS (64) words


def test_short_and_long_texts_go_in_separate_calls(split):
    texts = [SHORT_A, LONG_A, SHORT_B, LONG_B]
    assert split.scores("q", texts) == [_score(t) for t in texts]
    assert split._pipe.calls == [[SHORT_A, SHORT_B], [LONG_A, LONG_B]]


def test_scores_follow_input_order(split):
    texts = [LONG_B, SHORT_A, LONG_A]
    assert split.scores("q", texts) == [_score(t) for t in texts]


def test_one_group_one_call(split):
    split.scores("q", [SHORT_A, SHORT_B])
    split.scores("q", [LONG_A])
    assert split._pipe.calls == [[SHORT_A, SHORT_B], [LONG_A]]


def test_empty_texts_no_call(split):
    assert split.scores("q", []) == []
    assert split._pipe.calls == []


@pytest.fixture
def devices(monkeypatch):
    """`compute` as a dict the test changes; fake pipelines, each one recorded when it is built."""
    assigned = {models.QUERY: "CPU", models.INDEX: "CPU"}
    built = []

    class Pipe(FakePipe):
        def __init__(self, folder, device, max_length):
            super().__init__(folder, device, max_length)
            built.append(self.key)

    async def device(db, use):
        return assigned[use]

    monkeypatch.setattr(models, "_pipeline", Pipe)
    monkeypatch.setattr(models, "_folder", lambda name: Path(name))
    monkeypatch.setattr(models, "_tokens", lambda folder, text: len(text.split()) + 2)
    monkeypatch.setattr(models.compute, "assigned", device)
    monkeypatch.setattr(models.compute, "ov_device", device)
    return assigned, built


async def _waits(devices, device):
    assigned, _ = devices
    assigned[models.INDEX] = device
    calls = []

    async def wait():
        calls.append(1)

    assert len(await models.Models().passages(None, ["t"] * 70, wait)) == 70
    return len(calls)


async def test_gpu_index_waits_before_each_batch(devices):
    assert await _waits(devices, "GPU") == 3  # 70 texts in batches of BATCH (32)


async def test_cpu_index_never_waits(devices):
    assert await _waits(devices, "CPU") == 0


async def test_both_uses_share_one_pipeline_and_a_change_drops_the_unused(devices):
    assigned, built = devices
    assigned[models.QUERY] = "NPU"
    m = models.Models()

    async def wait():
        pass

    await m.query(None, "w " * 100)  # too long for the NPU's shape: the CPU pipeline
    await m.passages(None, ["a"], wait)
    assert built == [("CPU", 8192)]  # built once for both uses
    assigned[models.INDEX] = "GPU"
    await m.passages(None, ["a"], wait)
    assert set(m._pipes) == {("CPU", 8192), ("GPU", 8192)}  # the NPU query still needs the CPU one
    assigned[models.QUERY] = "GPU"
    await m.query(None, "q")
    assert set(m._pipes) == {("GPU", 8192)}


async def test_a_query_goes_before_the_next_index_batch(devices, monkeypatch):
    order, gate = [], threading.Event()

    class Pipe:
        def __init__(self, folder, device, max_length):
            pass

        def embed_documents(self, texts):
            order.append("batch")
            gate.wait(5)  # the first batch runs until the query waits for the lock
            return [[0.0]] * len(texts)

        def embed_query(self, text):
            order.append("query")
            return [0.0]

    async def wait():
        pass

    monkeypatch.setattr(models, "_pipeline", Pipe)
    m = models.Models()
    index = asyncio.create_task(m.passages(None, ["t"] * (2 * models.BATCH), wait))
    while not order:
        await asyncio.sleep(0.01)
    query = asyncio.create_task(m.query(None, "q"))
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.gather(index, query)
    assert order == ["batch", "query", "batch"]
