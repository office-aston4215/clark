"""The `voice.stt` / `voice.tts` settings: an ordered list of providers, tried first to last."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from clark.protocol.contracts import ProviderEntry

# The Korean voice of a TTS entry without `voice`.
SUPERTONIC_VOICE = "M3"  # the owner's choice (2026-12-23); Supertonic 3's styles speak every language, and docs/research/local-models.md measured F1
# A Neural voice: Azure sends word boundaries for it (the owner's cloud check, 2026-12-10). The MAI voice
# ko-KR-Haena:MAI-Voice-2.1-Flash spoke but sent none, so a cut-in could not tell what was heard.
AZURE_VOICE = "ko-KR-GookMinNeural"
# Owner check: "George", ElevenLabs' documented example voice, on its multilingual models; that it is verified for
# Korean needs a keyed call (GET /v1/voices, verified_languages).
ELEVENLABS_VOICE = "JBFqnCBsd6RMkjVDRZzb"
SYSTEM_VOICE = ""  # Windows speech: the first installed ko-KR voice (an entry may name another)
# Supertonic 3's styles: the `voice_styles` files pinned in clark.voice.models
LOCAL_VOICES = {f"{sex[0]}{n}": f"{sex} {n}" for sex in ("Female", "Male") for n in range(1, 6)}
DEFAULT_VOICES = {
    "local": SUPERTONIC_VOICE,
    "system": SYSTEM_VOICE,
    "azure": AZURE_VOICE,
    "elevenlabs": ELEVENLABS_VOICE,
}


class VoiceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["elevenlabs", "azure", "local", "system"]
    model: str | None = None
    voice: str | None = None

    def speaker(self) -> str:
        """The voice a TTS entry speaks with: its own, else the provider's Korean default."""
        return self.voice or DEFAULT_VOICES[self.provider]

    def for_device(self, tts: bool = False) -> ProviderEntry:
        """What a device may see: a TTS entry names its voice."""
        return ProviderEntry(
            provider=self.provider, model=self.model, voice=(self.speaker() if tts else self.voice) or None
        )


def parse(value: object) -> list[VoiceEntry]:
    """ValueError (one owner-readable message) for an empty list, an unknown provider or field, or a provider listed
    twice."""
    if not isinstance(value, list):
        raise ValueError("The setting must be a JSON list of entries.")  # noqa: TRY004 - callers catch ValueError only
    if not value:
        raise ValueError('The list is empty. Give at least one provider, e.g. [{"provider": "local"}].')
    entries = []
    for i, raw in enumerate(value, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"Entry {i}: must be a JSON object.")  # noqa: TRY004
        try:
            entry = VoiceEntry.model_validate(raw)
        except ValidationError as e:
            problem = e.errors()[0]
            where = ".".join(str(p) for p in problem["loc"])
            raise ValueError(f"Entry {i}: {where or 'entry'}: {problem['msg']}") from None
        if any(entry.provider == e.provider for e in entries):
            raise ValueError(f"Entry {i}: {entry.provider} is already in the list.")
        entries.append(entry)
    return entries
