"""Provider tokens against fake endpoints (httpx MockTransport): no request reaches ElevenLabs or Azure. Keys come
from a fake pool; their values from a fake keyring."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from clark.kernel import google
from clark.kernel import keys as keys_module
from clark.kernel.keys import Key, NoKey, secret_name
from clark.voice import tokens
from clark.voice.providers import VoiceEntry


class Store:
    def __init__(self, *pool: Key):
        self.pool, self.broken = list(pool), []

    async def usable(self, provider):
        return [k for k in self.pool if k.provider == provider and k.id not in self.broken]

    async def mark_broken(self, key, code):
        self.broken.append(key.id)
        return True

    async def mark_used(self, key_id):
        self.used = [*getattr(self, "used", []), key_id]


def key(id_, provider, region=None):
    return Key(id_, provider, "api_key", id_, region)


@pytest.fixture
def requests(monkeypatch):
    seen: list[httpx.Request] = []
    refused = {  # values the fake endpoints answer 401 to, with ElevenLabs' error body shape
        "KEY-AZ-1": {"detail": "bad key"},
        "KEY-EL-BAD": {"detail": {"status": "invalid_api_key", "message": "Invalid API key"}},
        "KEY-EL-QUOTA": {"detail": {"status": "quota_exceeded", "message": "quota"}},
    }

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        value = request.headers.get("xi-api-key") or request.headers.get("Ocp-Apim-Subscription-Key")
        if value in refused:
            return httpx.Response(401, json=refused[value])
        if request.url.host == "api.elevenlabs.io":
            return httpx.Response(200, json={"token": "sutkn_secret"})
        return httpx.Response(200, text="eyJ.azure.secret")

    monkeypatch.setattr(tokens, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    values = {"el": "KEY-EL", "el-bad": "KEY-EL-BAD", "el-quota": "KEY-EL-QUOTA", "az1": "KEY-AZ-1", "az2": "KEY-AZ-2"}
    monkeypatch.setattr(keys_module, "secret", {secret_name(k): v for k, v in values.items()}.get)
    return seen


async def test_elevenlabs_single_use_token(requests):
    before = datetime.now(UTC)
    t = await tokens.mint(VoiceEntry(provider="elevenlabs"), "tts", Store(key("el", "elevenlabs")))
    (r,) = requests
    assert r.method == "POST" and str(r.url) == "https://api.elevenlabs.io/v1/single-use-token/tts_websocket"
    assert r.headers["xi-api-key"] == "KEY-EL"
    assert t.token == "sutkn_secret" and "sutkn_secret" not in repr(t) and t.region is None
    assert before + timedelta(minutes=15) <= t.expires_at <= datetime.now(UTC) + timedelta(minutes=15)


async def test_azure_token_in_the_keys_region(requests):
    t = await tokens.mint(VoiceEntry(provider="azure"), "stt", Store(key("az2", "azure", "koreacentral")))
    (r,) = requests
    assert r.method == "POST"
    assert str(r.url) == "https://koreacentral.api.cognitive.microsoft.com/sts/v1.0/issueToken"
    assert r.headers["Ocp-Apim-Subscription-Key"] == "KEY-AZ-2"
    assert r.headers["Content-type"] == "application/x-www-form-urlencoded"
    assert t.token == "eyJ.azure.secret" and t.region == "koreacentral"
    assert t.expires_at <= datetime.now(UTC) + timedelta(minutes=10)


async def test_a_401_goes_to_the_next_key_and_its_region(requests):
    store = Store(key("az1", "azure", "eastus"), key("az2", "azure", "koreacentral"))
    t = await tokens.mint(VoiceEntry(provider="azure"), "tts", store)
    assert [r.url.host for r in requests] == [
        "eastus.api.cognitive.microsoft.com",
        "koreacentral.api.cognitive.microsoft.com",
    ]
    assert t.region == "koreacentral" and store.broken == ["az1"]


async def test_elevenlabs_401_is_refused_only_for_an_invalid_key(requests):
    """ElevenLabs answers 401 also for quota_exceeded and missing_permissions: only invalid_api_key marks the key
    broken; another 401 skips the key for this call."""
    store = Store(key("el-quota", "elevenlabs"), key("el-bad", "elevenlabs"), key("el", "elevenlabs"))
    t = await tokens.mint(VoiceEntry(provider="elevenlabs"), "stt", store)
    assert t.token == "sutkn_secret" and len(requests) == 3
    assert store.broken == ["el-bad"]
    with pytest.raises(httpx.HTTPStatusError):  # only the quota key: its failure is raised, not NoKey
        await tokens.mint(VoiceEntry(provider="elevenlabs"), "stt", Store(key("el-quota", "elevenlabs")))


async def test_empty_pool_raises_no_key_without_a_request(requests):
    with pytest.raises(NoKey, match="No usable elevenlabs key"):
        await tokens.mint(VoiceEntry(provider="elevenlabs"), "stt", Store())
    assert requests == []


async def test_every_key_refused_is_no_key(requests):
    store = Store(key("az1", "azure", "eastus"))
    with pytest.raises(NoKey):
        await tokens.mint(VoiceEntry(provider="azure"), "stt", store)
    assert store.broken == ["az1"]


def test_token_client_bounded():
    """A provider that goes silent ends the call after the shared 120 s of silence (D-AV), with the pool unbounded."""
    assert tokens._client().timeout == google.TIMEOUT


def answering(monkeypatch, *bodies):
    seen, left = [], list(bodies)

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=left.pop(0))

    monkeypatch.setattr(tokens, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    return seen


async def test_elevenlabs_voices_of_every_page(requests, monkeypatch):
    seen = answering(
        monkeypatch,
        {"voices": [{"voice_id": "a", "name": "Ann"}], "has_more": True, "next_page_token": "p2"},
        {"voices": [{"voice_id": "b", "name": None}], "has_more": False, "next_page_token": None},
    )
    assert await tokens.voices("elevenlabs", Store(key("el", "elevenlabs"))) == {"a": "Ann", "b": "b"}
    assert [r.url.params.get("next_page_token") for r in seen] == [None, "p2"]
    assert seen[0].url.path == "/v2/voices" and seen[0].headers["xi-api-key"] == "KEY-EL"


async def test_azure_voices_that_speak_korean(requests, monkeypatch):
    def voice(short, name, locale, **more):
        return {"ShortName": short, "DisplayName": name, "Gender": "Female", "Locale": locale, **more}

    seen = answering(
        monkeypatch,
        [
            voice("en-US-AvaMultilingualNeural", "Ava Multilingual", "en-US", SecondaryLocaleList=["ko-KR"]),
            voice("en-US-JennyNeural", "Jenny", "en-US"),
            voice("ko-KR-Haena:MAI-Voice-2.1-Flash", "Haena", "ko-KR"),
            voice("ko-KR-SunHiNeural", "Sun-Hi", "ko-KR"),
        ],
    )
    found = await tokens.voices("azure", Store(key("az2", "azure", "koreacentral")))
    assert list(found.items()) == [
        ("ko-KR-SunHiNeural", "Sun-Hi, female"),
        ("en-US-AvaMultilingualNeural", "Ava Multilingual, female, en-US"),
    ]
    assert str(seen[0].url) == "https://koreacentral.tts.speech.microsoft.com/cognitiveservices/voices/list"
