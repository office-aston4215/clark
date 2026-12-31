"""The local voice models: where each file comes from, its pin, and its download (setup, and the echo check)."""

from collections.abc import Callable
from pathlib import Path

from clark.device import vad
from clark.voice import local_stt, local_tts

# The voice models, each file from a pinned revision with its SHA-256 (the Hub's LFS oid; for the
# small files, hashed when pinned on 2026-12-10). path under VOICE_DIR -> (url, sha256)
VOICE_DIR = local_stt.MODELS_DIR
# OpenVINO's own int8 IR, MIT
_WHISPER = (
    "https://huggingface.co/OpenVINO/whisper-large-v3-turbo-int8-ov/resolve/b568445dd5dc8c695bde596f8acbb4694fd6ba64/"
)
# the revision supertonic 1.3.1 pins; OpenRAIL-M
_SUPERTONIC = "https://huggingface.co/Supertone/supertonic-3/resolve/724fb5abbf5502583fb520898d45929e62f02c0b/"
# the int8 one; BSD-2-Clause
_SMART_TURN = (
    "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/"
    "f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx"
)


def _files(folder: str, base: str, shas: dict[str, str]) -> dict[str, tuple[str, str]]:
    return {f"{folder}/{name}": (base + name, sha) for name, sha in shas.items()}


VOICE_FILES: dict[str, tuple[str, str]] = {
    **_files(
        local_stt.WHISPER,
        _WHISPER,
        {
            "added_tokens.json": "3c51f66c4c21f9e126970078f11ae77a78c74aee8df606ee9daba86e467108e0",
            "config.json": "bfd92c097547ab12cb42abae8008be5a59a91fdc5ab39acce24489eb8a3e8a86",
            "generation_config.json": "4617fcca458af3b91a103143aaac919c1ab6680b552d7abd10811b7248bd77b4",
            "merges.txt": "2df2990a395e35e8dfbc7511e08c12d56018d8d04691e0133e5d63b21e154dc6",
            "normalizer.json": "bf1c507dc8724ca9cf9903640dacfb69dae2f00edee4f21ceba106a7392f26dd",
            "openvino_config.json": "9da38e88cec069ad54699d627f1c59d36c36a3dfb54b5e1bb5cfdf5832efaf03",
            "openvino_decoder_model.bin": "c064991cbafc4381567d29972b7013dc24026de9c326d03eb1e6e4fc44aa959f",
            "openvino_decoder_model.xml": "aeb09fafbf1c0cbf84baf30f46763436005822faf3b365359b8de0aa04f03047",
            "openvino_detokenizer.bin": "f2b3c47825a1089525ff65c0c8e49271e1dee69a401a04fc827ac2de5b7766e4",
            "openvino_detokenizer.xml": "6e106a14f14b0771b46b7948a99b1d819ff93b2455b7da8f47761ab9dba9dc56",
            "openvino_encoder_model.bin": "0590a8f35f96d57801c55990028d917821ac721026e34b7f3f59d7561fc908e6",
            "openvino_encoder_model.xml": "60713d4ed3a8ac8ee020e11c4737ec276d14cabc6a082537bddf2c00ba6ce070",
            "openvino_tokenizer.bin": "adfa3d9a2920d0f314121270a960ab331ec0f05838544bb8ecaaa422282a6fd4",
            "openvino_tokenizer.xml": "cba304e7bad54773b9d2cbccfbc8501117ecf2e3c0f4f5331742a0a3c9feed93",
            "preprocessor_config.json": "654cf18d3e163b948ceaf9766da56ce0b52de265d58673cf61c9376f126bd499",
            "special_tokens_map.json": "baea4ea09372eb4fca86b4e4346139fd73cb807d5087e9de0948e971739c3e74",
            "tokenizer.json": "5c1bf30c9e716e1477bedef846b01be0013daecb89e9e3ef7ab89b23c178df1b",
            "tokenizer_config.json": "3c75940dfce3a294fca7041a5faff011677f1b68fa85e47511bb8cf6dccaded6",
            "vocab.json": "6788c80b082e9b0d1393147d3a3e62ba19285ac0c82ace8e5ef00f37ead58971",
        },
    ),
    **_files(
        local_tts.FOLDER,
        _SUPERTONIC,
        {
            "LICENSE": "0d944a9110fed9a9602d60e0423a272903e7bd21ab060490774efc77c2275e9f",
            "onnx/duration_predictor.onnx": "c3eb91414d5ff8a7a239b7fe9e34e7e2bf8a8140d8375ffb14718b1c639325db",
            "onnx/text_encoder.onnx": "c7befd5ea8c3119769e8a6c1486c4edc6a3bc8365c67621c881bbb774b9902ff",
            "onnx/tts.json": "42078d3aef1cd43ab43021f3c54f47d2d75ceb4e75f627f118890128b06a0d09",
            "onnx/unicode_indexer.json": "9bf7346e43883a81f8645c81224f786d43c5b57f3641f6e7671a7d6c493cb24f",
            "onnx/vector_estimator.onnx": "883ac868ea0275ef0e991524dc64f16b3c0376efd7c320af6b53f5b780d7c61c",
            "onnx/vocoder.onnx": "085de76dd8e8d5836d6ca66826601f615939218f90e519f70ee8a36ed2a4c4ba",
            "voice_styles/F1.json": "bbdec6ee00231c2c742ad05483df5334cab3b52fda3ba38e6a07059c4563dbc2",
            "voice_styles/F2.json": "7c722c6a72707b1a77f035d67f0d1351ba187738e06f7683e8c72b1df3477fc6",
            "voice_styles/F3.json": "12f6ef2573baa2defa1128069cb59f203e3ab67c92af77b42df8a0e3a2f7c6ab",
            "voice_styles/F4.json": "c2fa764c1225a76dfc3e2c73e8aa4f70d9ee48793860eb34c295fff01c2e032b",
            "voice_styles/F5.json": "45966e73316415626cf41a7d1c6f3b4c70dbc1ba2bee5c1978ef0ce33244fc8d",
            "voice_styles/M1.json": "e35604687f5d23694b8e91593a93eec0e4eca6c0b02bb8ed69139ab2ea6b0a5b",
            "voice_styles/M2.json": "b76cbf62bac707c710cf0ae5aba5e31eea1a6339a9734bfae33ab98499534a50",
            "voice_styles/M3.json": "ea1ac35ccb91b0d7ecad533a2fbd0eec10c91513d8951e3b25fbba99954e159b",
            "voice_styles/M4.json": "ca8eefad4fcd989c9379032ff3e50738adc547eeb5e221b82593a6d7b3bac303",
            "voice_styles/M5.json": "dd22b92740314321f8ae11c5e87f8dd60d060f15dd3a632b5adf77f471f77af2",
        },
    ),
    local_stt.SMART_TURN: (_SMART_TURN, "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"),
    vad.VAD: (vad.VAD_URL, vad.VAD_SHA256),  # the device app's pin (`python -m clark.device models`)
}


def fetch_voice_files(prefixes, fetch: Callable[[str, Path], None] = vad.download) -> None:
    """The VOICE_FILES whose path starts with one of `prefixes` (a device fetches only what it runs). Raises
    SetupError at the first failure."""
    for name, (url, sha) in VOICE_FILES.items():
        if name.startswith(tuple(prefixes)):
            vad.fetch_pinned(VOICE_DIR, name, url, sha, fetch)
