import pytest

from clark.voice import providers


def test_one_provider_only_is_valid():
    entries = providers.parse([{"provider": "local"}])
    assert [e.provider for e in entries] == ["local"]


def test_a_provider_appears_once_per_list():
    with pytest.raises(ValueError, match="Entry 2: azure is already in the list."):
        providers.parse([{"provider": "azure"}, {"provider": "azure"}])


def test_credential_and_region_are_not_entry_fields():
    for field in ("credential", "region"):
        with pytest.raises(ValueError, match=field):
            providers.parse([{"provider": "azure", field: "x"}])
    assert providers.parse([{"provider": "elevenlabs"}, {"provider": "azure"}])  # a keyed entry needs nothing else


def test_unknown_provider_refused():
    with pytest.raises(ValueError, match="provider"):
        providers.parse([{"provider": "acme"}])
    with pytest.raises(ValueError, match="key"):
        providers.parse([{"provider": "local", "api_key": "x"}])
    with pytest.raises(ValueError, match="empty"):
        providers.parse([])


def test_for_device_names_only_provider_model_voice():
    (e,) = providers.parse([{"provider": "elevenlabs", "voice": "v"}])
    sent = e.for_device()
    assert sent.voice == "v" and set(sent.model_dump()) == {"provider", "model", "voice"}


def test_tts_entry_without_voice_gets_the_korean_default():
    local, azure, eleven = providers.parse(
        [
            {"provider": "local"},
            {"provider": "azure"},
            {"provider": "elevenlabs", "voice": "mine"},
        ]
    )
    assert local.speaker() == providers.SUPERTONIC_VOICE
    assert azure.for_device(tts=True).voice == providers.AZURE_VOICE
    assert eleven.for_device(tts=True).voice == "mine"
    assert azure.for_device().voice is None  # an STT entry names no voice
