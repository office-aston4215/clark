"""OpenAI chat completions; with `base_url` also any OpenAI-compatible local server (provider `local`)."""

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import openai

from clark.kernel.toolspec import ToolSpec
from clark.providers.base import (
    ContextFull,
    Delta,
    LimitError,
    TextDelta,
    ThinkingDelta,
    ToolEvents,
    TransientError,
    TurnEnd,
    Unsupported,
    Usage,
    closed_transcript,
    reset_from_headers,
    run_tools,
    secret_or_limit,
    status_limit,
)

# 429 covers both rate limits and `insufficient_quota`; 401/403 are key and permission failures.
LIMIT_STATUSES = {401, 403, 429}


def limit_error(e: openai.APIStatusError, images: bool = False) -> LimitError | Unsupported | None:
    """The LimitError for a rate limit, quota or auth failure (401 marks the key broken, 403 only skips it), else None.
    With `images` in the request, a 400 or 500 whose message names images is the model refusing them (llama-server
    without a vision projector answers 500 "image input is not supported"): Unsupported."""
    if e.status_code in LIMIT_STATUSES:
        return status_limit(
            e.status_code, reset_from_headers(e.response.headers), f"openai: HTTP {e.status_code} {e.code}"
        )
    if images and e.status_code in (400, 500) and "image" in str(e.message).lower():
        return Unsupported(f"openai: the model takes no images (HTTP {e.status_code}: {e.message})")
    return None


def _messages(system: str, transcript: list[dict], local: bool) -> list[Any]:
    """`local`: the target is llama-server, which takes thinking back as `reasoning_content`. The OpenAI API has
    no such message field, so thinking is left out for it."""
    messages: list[Any] = [{"role": "system", "content": system}]
    for item in closed_transcript(transcript):
        role, c = item["role"], item["content"]
        last = messages[-1]
        # A turn's thinking comes first; its text and tool calls join the same assistant message.
        bare = last["role"] == "assistant" and last["content"] is None and "tool_calls" not in last
        if role == "thinking":
            if not local or not c["text"]:  # plain text, any maker's; no signature is sent
                continue
            if bare:
                last["reasoning_content"] += c["text"]
            else:
                messages.append({"role": "assistant", "content": None, "reasoning_content": c["text"]})
        elif role == "assistant":
            if bare:
                last["content"] = c["text"]
            else:
                messages.append({"role": "assistant", "content": c["text"]})
        elif role == "tool_call":
            call = {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": json.dumps(c["args"])},
            }
            if last["role"] == "assistant":
                last.setdefault("tool_calls", []).append(call)
            else:
                messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        elif role == "tool_result":
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": c["output"]})
        else:  # user, system
            content = c["text"]
            if image := c.get("image"):
                url = f"data:{image['media_type']};base64,{base64.b64encode(image['data']).decode()}"
                content = [{"type": "text", "text": content}, {"type": "image_url", "image_url": {"url": url}}]
            messages.append({"role": "user", "content": content})
    return messages


def _args(text: str) -> dict | str:
    """A call's arguments, or their text when they are not a JSON object."""
    try:
        args = json.loads(text or "{}")
    except ValueError:
        return text
    return args if isinstance(args, dict) else text


class OpenAiProvider:
    def __init__(self, model: str, credential: str | None, base_url: str | None, local: bool = False):
        self.model, self.credential, self.base_url, self.local = model, credential, base_url, local
        self._client: openai.AsyncOpenAI | None = None  # one per provider object, closed in aclose()
        self._key: str | None = None  # the key the client was built with

    async def aclose(self) -> None:
        if self._client:
            client, self._client = self._client, None
            await client.close()

    async def stream(
        self, system: str, transcript: list[dict], tools: list[ToolSpec], events: ToolEvents
    ) -> AsyncIterator[Delta]:
        try:
            key = secret_or_limit(self.credential)
        except LimitError:
            if not self.local:
                raise
            key = "unused"  # local servers ignore the key, but the client requires one
        messages = _messages(system, transcript, self.local)
        tool_defs: list[Any] = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.schema}}
            for t in tools
        ]
        try:
            if key != self._key:  # the client holds the value it was made with
                await self.aclose()
                self._key = key
            # The library's own retries and timeout are off: Clark adds no limits of its own (D-Z).
            client = self._client = self._client or openai.AsyncOpenAI(
                api_key=key, base_url=self.base_url, max_retries=0, timeout=None
            )
            tool_kw: dict[str, Any] = {"tools": tool_defs} if tool_defs else {}
            if self.local:  # llama-server then streams `prompt_progress` chunks while it prefills: each one is progress
                tool_kw["extra_body"] = {"return_progress": True}
            while True:
                text, thinking, calls, usage = "", "", {}, None
                stream = await client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    stream=True,
                    stream_options={"include_usage": True},
                    **tool_kw,
                )
                async for chunk in stream:
                    events.progress()  # a chunk of any kind
                    usage = chunk.usage or usage  # the last chunk carries it, with no choices
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    # llama-server streams thinking in a field the SDK does not declare; the SDK keeps it as an extra.
                    if reasoning := getattr(delta, "reasoning_content", None):
                        thinking += reasoning
                        yield ThinkingDelta(reasoning)
                    if delta.content:
                        text += delta.content
                        yield TextDelta(delta.content)
                    for tc in delta.tool_calls or []:
                        call = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        call["id"] = tc.id or call["id"]
                        if tc.function:
                            call["name"] = tc.function.name or call["name"]
                            call["arguments"] += tc.function.arguments or ""
                if usage:  # a server that sends none (some local ones) leaves the call unmetered
                    cached = getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0  # counted in prompt_tokens
                    metered = Usage(usage.prompt_tokens - cached, usage.completion_tokens, cached, 0)
                    await events.usage("local" if self.local else "openai", self.model, metered)
                if not calls:
                    yield TurnEnd()
                    return
                messages.append(
                    {
                        "role": "assistant",
                        "content": text or None,
                        **({"reasoning_content": thinking} if thinking and self.local else {}),
                        "tool_calls": [
                            {
                                "id": c["id"],
                                "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"]},
                            }
                            for c in calls.values()
                        ],
                    }
                )
                asked = [(c["id"], c["name"], _args(c["arguments"])) for c in calls.values()]
                for (call_id, *_), result in zip(asked, await run_tools(tools, events, asked), strict=True):
                    messages.append({"role": "tool", "tool_call_id": call_id, "content": result.text})
        except openai.APIStatusError as e:
            if e.status_code == 400 and e.code == "context_length_exceeded":
                raise ContextFull("openai: context_length_exceeded") from e
            if limited := limit_error(e, any(i["content"].get("image") for i in transcript)):
                raise limited from e
            if isinstance(e, openai.InternalServerError):
                raise TransientError(f"openai: HTTP {e.status_code}") from e
            raise
        except openai.APIConnectionError as e:  # includes APITimeoutError
            raise TransientError(f"openai: {type(e).__name__}") from e
