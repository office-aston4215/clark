"""A user item with `image` reaches each provider's request in that SDK's documented image format."""

import base64
from types import SimpleNamespace

import httpx
import openai
import pytest

from clark.providers import claude_sdk, gemini, openai_api
from clark.providers.base import Unsupported

PNG = b"\x89PNG\r\n\x1a\nraw"
B64 = base64.b64encode(PNG).decode()
ITEM = {"role": "user", "content": {"text": "look", "image": {"media_type": "image/png", "data": PNG}}}


class Events:
    def progress(self): ...
    async def started(self, *a): ...
    async def finished(self, *a): ...


def test_openai_sends_image():
    assert openai_api._messages("s", [ITEM], local=False)[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{B64}"}},
        ],
    }


def test_gemini_sends_image():
    (content,) = gemini._contents([ITEM])
    text, image = content.parts
    assert text.text == "look"
    assert image.inline_data.data == PNG and image.inline_data.mime_type == "image/png"


async def test_claude_sdk_sends_image():
    sent = []

    class FakeClient:
        async def query(self, prompt):
            sent.append([m async for m in prompt])

        async def receive_response(self):
            return
            yield

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FakeClient()
    [d async for d in provider.stream("s", [ITEM], [], Events())]
    (message,) = sent[0]
    blocks = message["message"]["content"]
    assert message["type"] == "user" and blocks[0]["type"] == "text" and "look" in blocks[0]["text"]
    assert blocks[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": B64}}


async def test_claude_sdk_plain_text_stays_a_string():
    sent = []

    class FakeClient:
        async def query(self, prompt):
            sent.append(prompt)

        async def receive_response(self):
            return
            yield

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FakeClient()
    [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], Events())]
    assert isinstance(sent[0], str)


def _status_error(status: int, message: str) -> openai.APIStatusError:
    request = httpx.Request("POST", "http://127.0.0.1:1/v1/chat/completions")
    response = httpx.Response(status, request=request)
    return openai.APIStatusError(message, response=response, body=None)


def test_local_model_without_vision_is_unsupported():
    refusal = _status_error(500, "image input is not supported - hint: provide the mmproj")
    limit = openai_api.limit_error(refusal, images=True)
    assert isinstance(limit, Unsupported) and "takes no images" in str(limit)
    assert openai_api.limit_error(refusal, images=False) is None  # not an image request: a real failure


async def test_local_without_vision_raises_unsupported_from_stream(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def create(self, **kwargs):
            raise _status_error(500, "image input is not supported")

        async def close(self):
            pass

    monkeypatch.setattr(openai_api.openai, "AsyncOpenAI", FakeClient)
    provider = openai_api.OpenAiProvider("qwen", "", "http://127.0.0.1:1/v1", local=True)
    with pytest.raises(Unsupported):
        [d async for d in provider.stream("s", [ITEM], [], Events())]
