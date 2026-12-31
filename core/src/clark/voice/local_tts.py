"""Local TTS: Supertonic 3 through OpenVINO on the device setting `compute` assigns to `tts`
(CPU or an Intel GPU), one sentence at a time, cut into FRAME_MS frames of s16le mono PCM."""

from typing import Any

import numpy as np

from clark.kernel import compute
from clark.protocol.contracts import FRAME_MS
from clark.voice import providers
from clark.voice.local_stt import CACHE_DIR, model_path

FOLDER = "supertonic-3"
# supertonic's session attributes -> its ONNX files
SESSIONS = {
    "dp_ort": "duration_predictor",
    "text_enc_ort": "text_encoder",
    "vector_est_ort": "vector_estimator",
    "vocoder_ort": "vocoder",
}
# A GPU compiles new kernels for every new input length (2-13 s each, measured), so off the CPU the text and latent
# axes are padded (masked) to a few sizes: level n holds TEXT_BUCKET * 2**n text ids (about 2.5 per Korean character)
# and LATENT_BUCKET * 2**n latent frames (about 2.2 s of audio * 2**n). Levels below WARM_LEVELS (up to about 18 s of
# audio) are compiled at load; a longer sentence compiles its level when it first comes.
TEXT_BUCKET = 32
LATENT_BUCKET = 32
WARM_LEVELS = 4
TEXT_AXES = {"text_ids", "text_mask", "text_emb"}  # inputs whose last axis is the text
LATENT_AXES = {"noisy_latent", "latent_mask", "latent"}
CROPS = {"text_emb": "text", "denoised_latent": "latent", "wav_tts": "wav"}  # outputs cut back to the real length


def _level(n: int, bucket: int) -> int:
    """The smallest level whose size holds `n`."""
    return 0 if n <= bucket else (-(-n // bucket) - 1).bit_length()


class _OvSession:
    """Stands in for an onnxruntime session so Supertonic's pipeline runs on OpenVINO."""

    def __init__(self, path, device: str, wav_per_latent: int):
        import openvino as ov  # here: only `voice` loads it

        props = {} if device == "CPU" else {"CACHE_DIR": str(CACHE_DIR)}
        self._compiled = ov.Core().compile_model(str(path), device, props)
        self._pad, self._wav_per_latent = device != "CPU", wav_per_latent

    def run(self, _names, feeds):
        if not self._pad:
            return list(self._compiled(feeds).values())
        size = {"text": 0, "latent": 0}
        for name, value in feeds.items():
            size["text" if name in TEXT_AXES else "latent" if name in LATENT_AXES else "other"] = value.shape[-1]
        level = max(_level(size["text"], TEXT_BUCKET), _level(size["latent"], LATENT_BUCKET))
        out = self._compiled(self._padded(feeds, level))
        size["wav"] = size["latent"] * self._wav_per_latent
        return [
            v[..., : size[CROPS[port.get_any_name()]]] if port.get_any_name() in CROPS else v for port, v in out.items()
        ]

    def _padded(self, feeds: dict, level: int) -> dict:
        def pad(value, to):
            return np.pad(value, [(0, 0)] * (value.ndim - 1) + [(0, to - value.shape[-1])])

        return {
            name: pad(v, TEXT_BUCKET << level)
            if name in TEXT_AXES
            else pad(v, LATENT_BUCKET << level)
            if name in LATENT_AXES
            else v
            for name, v in feeds.items()
        }

    def warm(self) -> None:
        """Compiles the first WARM_LEVELS sizes now, on zeros of each input's shape."""
        if not self._pad:
            return
        for level in range(WARM_LEVELS):
            feeds = {}
            for port in self._compiled.inputs:
                name = port.get_any_name()
                shape = [d.get_length() if d.is_static else 1 for d in port.get_partial_shape()]
                if name in TEXT_AXES or name in LATENT_AXES:
                    shape[-1] = (TEXT_BUCKET if name in TEXT_AXES else LATENT_BUCKET) << level
                feeds[name] = np.zeros(shape, dtype=port.get_element_type().to_dtype())
            self._compiled(feeds)


class _Supertonic:
    def __init__(self, device: str):
        from supertonic import TTS

        folder = model_path(FOLDER)
        # ponytail: supertonic builds onnxruntime CPU sessions first, replaced at once (a second or two at load);
        # build its engine from the loader's parts if that load time matters.
        self._tts = TTS(model="supertonic-3", model_dir=folder, auto_download=False)
        engine = self._tts.model
        for attr, name in SESSIONS.items():
            session = _OvSession(
                folder / "onnx" / f"{name}.onnx", device, engine.base_chunk_size * engine.chunk_compress_factor
            )
            session.warm()
            setattr(engine, attr, session)
        self._styles: dict[str, Any] = {}  # supertonic Styles

    def synthesize(self, text: str, voice: str) -> tuple[int, np.ndarray]:
        """(sample rate, float samples). Characters Supertonic cannot say are left out instead of refusing the
        sentence."""
        if voice not in self._styles:
            self._styles[voice] = self._tts.get_voice_style(voice)
        _, unsupported = self._tts.model.text_processor.validate_text(text)
        text = "".join(c for c in text if c not in unsupported)
        if not any(c.isalnum() for c in text):
            return self._tts.sample_rate, np.zeros(0, dtype=np.float32)
        wav, _ = self._tts.synthesize(text, voice_style=self._styles[voice], lang="ko")
        return self._tts.sample_rate, np.asarray(wav, dtype=np.float32).reshape(-1)


class LocalTts:
    """Supertonic loads at `voice` start on its assigned device and again when setting `compute`
    changes, which `voice` watches (`compute.Loaded`, watched)."""

    def __init__(self, db, load=_Supertonic):
        self.db, self._load = db, load
        self._engine = compute.Loaded("tts", watched=True)

    async def load(self) -> None:
        await self._engine.load(self.db, self._load)

    async def speak(self, text: str, voice: str = providers.SUPERTONIC_VOICE) -> tuple[int, list[bytes]]:
        """One sentence in `voice`: (sample rate, its FRAME_MS frames of s16le mono PCM)."""
        rate, wav = await self._engine.run(self.db, self._load, "synthesize", text, voice)
        step = rate * FRAME_MS // 1000
        pcm = (np.clip(wav, -1, 1) * 32767).astype("<i2")
        pcm = np.pad(pcm, (0, -len(pcm) % step)).tobytes()  # the last frame padded with silence
        return rate, [pcm[i : i + step * 2] for i in range(0, len(pcm), step * 2)]
