"""Short-lived provider tokens for the devices. The key stays in keyring `clark.core` and
on this computer; only the token goes to a device. Neither is ever logged, stored or shown in a repr. `voices` lists
what a cloud provider can speak with, for Settings, with the same keys.

Keys come from the pool (D-DY): `mint` tries the provider's usable keys in priority order; a refused key (Azure: a
401; ElevenLabs: a 401 with `invalid_api_key`) is marked broken, and any failure goes on to the next key. An Azure
token carries its key's region.

Verified against the providers' docs (2026-12-10):
- ElevenLabs: POST https://api.elevenlabs.io/v1/single-use-token/{token_type} with the key as `xi-api-key`;
  token types `realtime_scribe` (Scribe realtime STT) and `tts_websocket`; answer `{"token": ...}`, valid 15 minutes and
  consumed on use (https://elevenlabs.io/docs/api-reference/tokens/create).
- Azure Speech: POST https://<region>.api.cognitive.microsoft.com/sts/v1.0/issueToken with the key as
  `Ocp-Apim-Subscription-Key`; the body is the token (a JWT), valid 10 minutes
  (https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-speech-to-text-short#authentication).

Voice lists (2026-12-23):
- ElevenLabs: GET https://api.elevenlabs.io/v2/voices, at most 100 a page, the next by `next_page_token`
  (https://elevenlabs.io/docs/api-reference/voices/search).
- Azure Speech: GET https://<region>.tts.speech.microsoft.com/cognitiveservices/voices/list
  (https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech#get-a-list-of-voices).
"""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Literal, TypeGuard

import httpx

from clark.kernel import google
from clark.kernel.keys import Key, KeyStore, with_key
from clark.protocol.contracts import EntryToken
from clark.voice.providers import VoiceEntry

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/single-use-token/{kind}"
AZURE_URL = "https://{region}.api.cognitive.microsoft.com/sts/v1.0/issueToken"
ELEVENLABS_VOICES_URL = "https://api.elevenlabs.io/v2/voices"
AZURE_VOICES_URL = "https://{region}.tts.speech.microsoft.com/cognitiveservices/voices/list"
ELEVENLABS_TOKEN_SECONDS = 15 * 60  # the provider's life of a single-use token
AZURE_TOKEN_SECONDS = 10 * 60  # the provider's life of an issueToken token


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=google.TIMEOUT)  # 120 s of silence (D-AV); httpx retries nothing (D-Z)


async def _post(url: str, headers: dict, life: int, read, region: str | None = None) -> EntryToken:
    expires_at = datetime.now(UTC) + timedelta(seconds=life)  # from before the request: never later than the real one
    async with _client() as http:
        response = await http.post(url, headers=headers)
        response.raise_for_status()  # a refused key or a quota: HTTPStatusError names only the status and URL
        return EntryToken(token=read(response), expires_at=expires_at, region=region)


async def elevenlabs(value: str, kind: Literal["realtime_scribe", "tts_websocket"]) -> EntryToken:
    return await _post(
        ELEVENLABS_URL.format(kind=kind), {"xi-api-key": value}, ELEVENLABS_TOKEN_SECONDS, lambda r: r.json()["token"]
    )


async def azure(key: Key, value: str) -> EntryToken:
    """The token of one Azure key, asked in that key's region; the token carries the region to the device."""
    headers = {"Ocp-Apim-Subscription-Key": value, "Content-type": "application/x-www-form-urlencoded"}
    return await _post(
        AZURE_URL.format(region=key.region), headers, AZURE_TOKEN_SECONDS, lambda r: r.text.strip(), key.region
    )


def _refused(e: Exception) -> TypeGuard[httpx.HTTPStatusError]:
    """Azure: a 401 is the key itself."""
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code == HTTPStatus.UNAUTHORIZED


def _elevenlabs_refused(e: Exception) -> bool:
    """ElevenLabs answers 401 also for `quota_exceeded` and `missing_permissions`: the key is refused only when
    `detail.status` (and `detail.code`, its newer name) is `invalid_api_key`
    (https://elevenlabs.io/docs/help-center/technical/api-error-code-400-or-401,
    https://elevenlabs.io/docs/eleven-api/resources/errors). Only those fields are read; the body is never logged."""
    if not _refused(e):
        return False
    try:
        detail = e.response.json().get("detail")
    except (ValueError, AttributeError):  # not JSON, or not an object
        return False
    return isinstance(detail, dict) and "invalid_api_key" in (detail.get("status"), detail.get("code"))


async def mint(entry: VoiceEntry, kind: Literal["stt", "tts"], store: KeyStore) -> EntryToken:
    """A token for a cloud entry of `voice.stt` or `voice.tts`, from the first of the provider's keys that works.
    NoKey when the provider has no usable key."""
    if entry.provider == "azure":
        return await with_key(store, "azure", azure, _refused)
    token_kind = "realtime_scribe" if kind == "stt" else "tts_websocket"
    return await with_key(store, "elevenlabs", lambda _key, value: elevenlabs(value, token_kind), _elevenlabs_refused)


async def _elevenlabs_voices(_key: Key, value: str) -> dict[str, str]:
    """The voices of the key's account."""
    found: dict[str, str] = {}
    params = {"page_size": "100", "sort": "name", "sort_direction": "asc"}
    async with _client() as http:
        while True:
            response = await http.get(ELEVENLABS_VOICES_URL, params=params, headers={"xi-api-key": value})
            response.raise_for_status()
            page = response.json()
            found |= {v["voice_id"]: v.get("name") or v["voice_id"] for v in page["voices"]}
            token = page.get("next_page_token")
            if not page.get("has_more") or not token or token == params.get("next_page_token"):
                return found
            params["next_page_token"] = token


async def _azure_voices(key: Key, value: str) -> dict[str, str]:
    """The voices that speak Korean, the Korean ones first. One named `<voice>:<model>` (MAI, HD) is left out: the MAI
    voice sent no word boundaries, so a cut-in could not tell what was heard (`providers.AZURE_VOICE`)."""
    async with _client() as http:
        response = await http.get(
            AZURE_VOICES_URL.format(region=key.region), headers={"Ocp-Apim-Subscription-Key": value}
        )
        response.raise_for_status()
    korean = [
        v
        for v in response.json()
        if ":" not in v["ShortName"] and "ko-KR" in (v["Locale"], *(v.get("SecondaryLocaleList") or ()))
    ]
    korean.sort(key=lambda v: (v["Locale"] != "ko-KR", v["DisplayName"], v["Locale"]))
    return {
        v["ShortName"]: ", ".join(
            [v["DisplayName"], v["Gender"].lower(), *([v["Locale"]] if v["Locale"] != "ko-KR" else [])]
        )
        for v in korean
    }


async def voices(provider: Literal["azure", "elevenlabs"], store: KeyStore) -> dict[str, str]:
    """The provider's voices, id to name, read with the first of its keys that works. NoKey as `mint`."""
    if provider == "azure":
        return await with_key(store, "azure", _azure_voices, _refused)
    return await with_key(store, "elevenlabs", _elevenlabs_voices, _elevenlabs_refused)
