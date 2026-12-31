"""Gemini through google-genai. The adapter runs the tool loop itself."""

import base64
import binascii
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx2  # google-genai's own transport
from google import genai
from google.genai import errors, types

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
    Usage,
    closed_transcript,
    run_tools,
    secret_or_limit,
    sign,
    signature_of,
    status_limit,
)

LIMIT_CODES = {401, 403, 429}
MAKER = "gemini"  # tags the signatures this adapter stores (base.sign); the provider's bytes are stored as base64


def _contents(transcript: list[dict]) -> list[types.Content]:
    names = {i["content"]["id"]: i["content"]["name"] for i in transcript if i["role"] == "tool_call"}
    contents: list[types.Content] = []
    for item in closed_transcript(transcript):
        role, c = item["role"], item["content"]
        if role == "thinking":
            # Only this adapter's own signed thoughts go back; another provider's signature means nothing here.
            try:
                signature = base64.b64decode(signature_of(MAKER, c) or "", validate=True)
            except (binascii.Error, ValueError):
                signature = b""
            if not signature:
                continue
            role, part = "model", types.Part(text=c["text"], thought=True, thought_signature=signature)
        elif role == "assistant":
            role, part = "model", types.Part.from_text(text=c["text"])
        elif role == "tool_call":
            # ponytail: calls recorded from another provider carry no thought signature. If such a call falls in
            # a Gemini 3 "current turn" (after an interrupted tool turn) the API may reject it. No documented
            # skip signature was found in the google-genai docs; add one here if Google documents it.
            role = "model"
            part = types.Part(function_call=types.FunctionCall(id=c["id"], name=c["name"], args=c["args"]))
        elif role == "tool_result":
            role = "user"
            part = types.Part.from_function_response(name=names[c["id"]], response={"output": c["output"]}, id=c["id"])
        else:  # user, system
            role, part = "user", types.Part.from_text(text=c["text"])
        parts = [part]
        if image := c.get("image"):
            parts.append(types.Part.from_bytes(data=image["data"], mime_type=image["media_type"]))
        if contents and contents[-1].role == role and contents[-1].parts is not None:
            contents[-1].parts.extend(parts)
        else:
            contents.append(types.Content(role=role, parts=parts))
    return contents


def _reset_at(e: errors.APIError) -> datetime | None:
    """The RetryInfo `retryDelay` (for example "33s") of a 429 response, if any."""
    details = e.details.get("error", {}).get("details", []) if isinstance(e.details, dict) else []
    for d in details:
        if isinstance(d, dict) and str(d.get("retryDelay", "")).endswith("s"):
            try:
                return datetime.now(UTC) + timedelta(seconds=float(d["retryDelay"][:-1]))
            except ValueError:
                return None
    return None


def limit_error(e: errors.APIError) -> LimitError | None:
    """The LimitError for a rate limit, quota or auth failure (an invalid key or 401 marks the key broken, 403 only
    skips it), else None."""
    reason = f"gemini: {e.code} {e.status}"
    # An invalid key arrives as 400 INVALID_ARGUMENT with ErrorInfo reason API_KEY_INVALID.
    if e.code == 400 and "API_KEY_INVALID" in str(e.details):
        return LimitError(_reset_at(e), reason, broken=True)
    return status_limit(e.code, _reset_at(e), reason) if e.code in LIMIT_CODES else None


def used(meta) -> Usage:
    """A response's `usage_metadata` as Clark counts it."""
    cached = meta.cached_content_token_count or 0  # counted in prompt_token_count
    output = (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0)  # thoughts bill as output
    return Usage((meta.prompt_token_count or 0) - cached, output, cached, 0)


class GeminiProvider:
    def __init__(self, model: str, credential: str | None):
        self.model, self.credential = model, credential
        self._client: genai.Client | None = None  # one per provider object, closed in aclose()
        self._key: str | None = None  # the key the client was built with

    async def aclose(self) -> None:
        if self._client:
            client, self._client = self._client, None
            await client.aio.aclose()

    async def stream(
        self, system: str, transcript: list[dict], tools: list[ToolSpec], events: ToolEvents
    ) -> AsyncIterator[Delta]:
        key = secret_or_limit(self.credential)
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name, description=t.description, parameters_json_schema=t.schema
                        )
                        for t in tools
                    ]
                )
            ]
            if tools
            else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        contents = _contents(transcript)
        try:
            if key != self._key:  # the client holds the value it was made with
                await self.aclose()
                self._key = key
            # Off: the library's implicit retries (attempts=1 means one try) and its request timeout (None).
            self._client = self._client or genai.Client(
                api_key=key,
                http_options=types.HttpOptions(timeout=None, retry_options=types.HttpRetryOptions(attempts=1)),
            )
            client = self._client.aio
            while True:
                parts: list[types.Part] = []
                meta = None
                async for chunk in await client.models.generate_content_stream(
                    model=self.model, contents=contents, config=config
                ):
                    events.progress()  # a chunk of any kind
                    meta = chunk.usage_metadata or meta  # the last chunk holds the call's totals
                    if not chunk.candidates or not chunk.candidates[0].content:
                        continue
                    for part in chunk.candidates[0].content.parts or []:
                        parts.append(part)  # kept whole: thought signatures must go back unchanged
                        if part.thought:
                            # The signature arrives on a thought part with or after the block's text: it closes it.
                            signature = part.thought_signature
                            tagged = sign(MAKER, base64.b64encode(signature).decode()) if signature else None
                            yield ThinkingDelta(part.text or "", tagged)
                        elif part.text:
                            yield TextDelta(part.text)
                if meta:
                    await events.usage("google", self.model, used(meta))
                calls = [p.function_call for p in parts if p.function_call]
                if not calls:
                    yield TurnEnd()
                    return
                contents.append(types.Content(role="model", parts=parts))
                # Gemini may omit the id; Clark records a generated one, the API gets back what it sent.
                asked = [(call.id or f"call_{uuid.uuid4().hex}", call.name or "", call.args or {}) for call in calls]
                results = [
                    types.Part.from_function_response(
                        name=call.name or "", response={"output": result.text}, id=call.id
                    )
                    for call, result in zip(calls, await run_tools(tools, events, asked), strict=True)
                ]
                contents.append(types.Content(role="user", parts=results))
        except errors.APIError as e:
            if e.code == 400 and "input token count" in (e.message or "").lower():
                raise ContextFull("gemini: the input token count exceeds the maximum") from e
            if limited := limit_error(e):
                raise limited from e
            if isinstance(e, errors.ServerError):
                raise TransientError(f"gemini: {e.code} {e.status}") from e
            raise
        except httpx2.TransportError as e:  # a connection that failed or broke: the library does not wrap it
            raise TransientError(f"gemini: {type(e).__name__}") from e
