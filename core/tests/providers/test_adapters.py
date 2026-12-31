"""Pure checks of the adapters' converters: transcript items to each provider's request shape, and back."""

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace

import httpx
import httpx2
import openai
import pytest
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from clark.agent.tools import tools_for
from clark.kernel.execution import LeaseLost
from clark.kernel.tool_result import ToolResult
from clark.kernel.toolspec import ToolSpec
from clark.providers import claude_sdk, gemini, openai_api
from clark.providers.base import (
    PARALLEL,
    LimitError,
    TextDelta,
    ThinkingDelta,
    TransientError,
    TurnEnd,
    Usage,
    closed_transcript,
    render,
    run_tools,
    split,
)


def transcript(signature: str) -> list[dict]:
    """A tool turn whose first thinking carries `signature`, then a closing answer with unsigned thinking."""
    return [
        {"role": "user", "content": {"text": "hi"}},
        {"role": "thinking", "content": {"text": "plan", "signature": signature}},
        {"role": "assistant", "content": {"text": "looking"}},
        {"role": "tool_call", "content": {"id": "c1", "name": "echo", "args": {"x": 1}}},
        {"role": "tool_result", "content": {"id": "c1", "output": "ok"}},
        {"role": "thinking", "content": {"text": "done"}},
        {"role": "assistant", "content": {"text": "fine"}},
    ]


TRANSCRIPT = transcript("claude_api:c2ln")


class Events:
    def __init__(self):
        self.log = []
        self.beats = 0
        self.usages = []

    def progress(self):
        self.beats += 1

    async def started(self, call_id, name, args):
        self.log.append(("started", call_id, name, args))

    async def finished(self, call_id, name, result):
        self.log.append(("finished", call_id, name, result.text))

    async def usage(self, provider, model, usage):
        self.usages.append((provider, model, usage))


def test_closed_transcript_answers_open_calls_only():
    items = [
        {"role": "tool_call", "content": {"id": "a", "name": "x", "args": {}}},
        {"role": "tool_call", "content": {"id": "b", "name": "x", "args": {}}},
        {"role": "tool_result", "content": {"id": "b", "output": "ok"}},
    ]
    out = closed_transcript(items)
    assert [(i["role"], i["content"]["id"]) for i in out] == [
        ("tool_call", "a"),
        ("tool_result", "a"),
        ("tool_call", "b"),
        ("tool_result", "b"),
    ]
    assert out[1]["content"]["output"].startswith("No result was recorded")


def test_closed_transcript_puts_the_results_of_calls_that_ran_at_once_after_their_calls():
    call = lambda i: {"role": "tool_call", "content": {"id": i, "name": "x", "args": {}}}
    result = lambda i: {"role": "tool_result", "content": {"id": i, "output": i}}
    out = closed_transcript([call("a"), call("b"), result("a"), call("c"), result("c"), result("b")])
    assert out == [call("a"), result("a"), call("b"), result("b"), call("c"), result("c")]
    again = {"role": "tool_result", "content": {"id": "a", "output": "second"}}  # an id used again later
    assert closed_transcript([call("a"), result("a"), call("a"), again]) == [call("a"), result("a"), call("a"), again]


async def test_reading_calls_of_one_answer_run_at_once_and_others_alone_in_their_place():
    running, peak, order = 0, {}, []

    def spec(name, **kw):
        async def handler(args):
            nonlocal running
            running += 1
            order.append(name)
            await asyncio.sleep(0.05 / args["n"])  # a later call ends first
            peak[name] = max(peak.get(name, 0), running)
            running -= 1
            return ToolResult(f"{name} {args['n']}")

        return ToolSpec(name, "", {}, handler, **{"effect": False, **kw})

    tools = [
        spec("web_fetch"),
        spec("mcp__s__get"),
        spec("mcp__s__set", effect=True),
        spec("browser_open"),
        spec("file_read", approval=True),
    ]
    names = [
        "web_fetch",
        "mcp__s__get",
        "web_fetch",
        "mcp__s__set",
        "browser_open",
        "browser_open",
        "file_read",
        "gone",
    ]
    events = Events()
    calls = [(f"c{n}", name, {"n": n}) for n, name in enumerate(names, 1)]
    results = await run_tools(tools, events, calls)
    assert [r.text for r in results] == [
        *(f"{name} {n}" for n, name in enumerate(names[:-1], 1)),
        "Unknown tool 'gone'.",
    ]
    assert peak == {"web_fetch": 3, "mcp__s__get": 2, "mcp__s__set": 1, "browser_open": 1, "file_read": 1}
    told = [(kind, call_id) for kind, call_id, *_ in events.log]
    assert told[:3] == [("started", f"c{n}") for n in (1, 2, 3)]  # no result splits the group
    assert told[6:] == [(kind, f"c{n}") for n in range(4, 9) for kind in ("started", "finished")]


async def test_a_lost_lease_ends_the_calls_running_beside_it():
    ended = []

    async def hang(args):
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(1)

    async def lost(args):
        await asyncio.sleep(0)
        raise LeaseLost("t")

    tools = [ToolSpec("web_fetch", "", {}, hang, effect=False), ToolSpec("web_search", "", {}, lost, effect=False)]
    with pytest.raises(LeaseLost):
        await run_tools(tools, Events(), [("a", "web_fetch", {}), ("b", "web_search", {})])
    assert ended == [1]


def test_the_parallel_tools_exist_and_have_no_effect():
    everything = {
        "web": True,
        "health": True,
        "memory": "write",
        "google_accounts": ["-"],
        "devices": ["-"],
        "paths": ["-"],
        "oversee": "all",
    }
    row = {"id": "", "slug": "", "permissions": everything}
    specs = {t.name: t for t in tools_for(row, SimpleNamespace(db=None, effect_key=None))}
    assert set(specs) >= PARALLEL and not any(specs[n].effect for n in PARALLEL)
    assert {n for n, t in specs.items() if claude_sdk._sdk_tool(t, {}).annotations} == PARALLEL


def test_openai_messages_carry_reasoning_content_to_local_only():
    assert openai_api._messages("sys", TRANSCRIPT, local=True) == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "looking",
            "reasoning_content": "plan",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "echo", "arguments": '{"x": 1}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "assistant", "content": "fine", "reasoning_content": "done"},
    ]
    # the OpenAI API has no reasoning_content message field: no thinking goes there
    assert all("reasoning_content" not in m for m in openai_api._messages("sys", TRANSCRIPT, local=False))


def test_gemini_contents_send_own_signed_thought_parts_only():
    contents = gemini._contents(transcript("gemini:c2ln"))
    assert [c.role for c in contents] == ["user", "model", "user", "model"]
    first = contents[1].parts
    assert first[0].thought and first[0].text == "plan" and first[0].thought_signature == b"sig"
    assert first[1].text == "looking" and not first[1].thought
    assert first[2].function_call.name == "echo"
    assert [p.text for p in contents[3].parts] == ["fine"]  # unsigned thinking is left out
    for other in ("claude_api:c2ln", "claude_sdk:c2ln", "gemini:not base64!"):
        parts = gemini._contents(transcript(other))[1].parts
        assert [p.text for p in parts] == ["looking", None] and not any(p.thought for p in parts)


def test_sdk_split_and_render_leave_thinking_out():
    history, new = split([*TRANSCRIPT, {"role": "system", "content": {"text": "note"}}])
    assert history == TRANSCRIPT and [i["role"] for i in new] == ["system"]
    assert split(TRANSCRIPT[:1]) == ([], TRANSCRIPT[:1])
    text = render(TRANSCRIPT)
    assert "plan" not in text and "done" not in text and "looking" in text


def openai_provider(monkeypatch, chunks_per_request):
    """An OpenAiProvider whose client streams the given delta dicts, one list per request; records requests."""
    sent, kwargs_seen = [], []

    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def create(self, **kwargs):
            sent.append(kwargs["messages"][:])
            kwargs_seen.append({k: v for k, v in kwargs.items() if k != "messages"})
            deltas = chunks_per_request.pop(0)

            async def chunks():
                for d in deltas:
                    if "usage" in d:  # the final chunk of include_usage: no choices
                        yield SimpleNamespace(choices=[], usage=d["usage"])
                        continue
                    delta = SimpleNamespace(**{"content": None, "tool_calls": None, **d})
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)

            return chunks()

        async def close(self):
            pass

    monkeypatch.setattr(openai_api.openai, "AsyncOpenAI", FakeClient)
    monkeypatch.setattr(openai_api, "secret_or_limit", lambda credential: "key")
    provider = openai_api.OpenAiProvider("qwen", "", "http://127.0.0.1:1/v1", local=True)
    provider.kwargs_seen = kwargs_seen  # the arguments of each request but its messages
    return provider, sent


def tool_call(index, id=None, name=None, arguments=None):
    return SimpleNamespace(index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments))


async def test_openai_streams_thinking_and_assembles_tool_calls(monkeypatch):
    first = [
        {"reasoning_content": "think"},
        {"content": "call"},
        {"tool_calls": [tool_call(0, "c1", "echo", '{"x"'), tool_call(1, "c2", "echo", "not json")]},
        {"tool_calls": [tool_call(0, arguments=": 1}")]},
    ]
    provider, sent = openai_provider(monkeypatch, [first, [{"content": "end"}]])

    async def handler(args):
        return ToolResult(f"got {args}")

    events = Events()
    tools = [ToolSpec("echo", "", {}, handler, effect=False)]
    deltas = [d async for d in provider.stream("s", [], tools, events)]
    assert deltas == [ThinkingDelta("think"), TextDelta("call"), TextDelta("end"), TurnEnd()]
    assert events.log == [
        ("started", "c1", "echo", {"x": 1}),
        ("finished", "c1", "echo", "got {'x': 1}"),
        ("started", "c2", "echo", {"raw_arguments": "not json"}),
        ("finished", "c2", "echo", "Tool arguments were not a JSON object; nothing was run."),
    ]
    turn = sent[1][-3]  # the assistant turn sent back in the tool loop
    assert turn["reasoning_content"] == "think" and turn["content"] == "call"
    assert [c["function"]["arguments"] for c in turn["tool_calls"]] == ['{"x": 1}', "not json"]


async def test_claude_sdk_thinking_blocks_end_even_unsigned():
    from claude_agent_sdk import AssistantMessage, ThinkingBlock

    class FakeClient:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield AssistantMessage([ThinkingBlock("a", ""), ThinkingBlock("b", "s")], "m")

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FakeClient()
    user = [{"role": "user", "content": {"text": "hi"}}]
    deltas = [d async for d in provider.stream("s", user, [], Events())]
    assert deltas == [ThinkingDelta("a", "claude_sdk:"), ThinkingDelta("b", "claude_sdk:s")]


async def test_claude_sdk_text_only_on_the_frame_is_not_lost():
    """Text normally arrives as partial events; a response that came without them (the CLI's non-streaming
    fallback) carries it on the assistant frame alone. It is yielded, and text that streamed is not yielded twice."""
    from claude_agent_sdk import AssistantMessage, StreamEvent, TextBlock

    class FakeClient:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield AssistantMessage([TextBlock("[Conversation] Done.")], "m")  # no partial events at all
            yield StreamEvent(
                "u",
                "s",
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "[Report] Hi"}},
            )
            yield AssistantMessage([TextBlock("[Report] Hi there.")], "m")  # the frame repeats what streamed

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FakeClient()
    user = [{"role": "user", "content": {"text": "hi"}}]
    deltas = [d async for d in provider.stream("s", user, [], Events())]
    assert deltas == [TextDelta("[Conversation] Done."), TextDelta("[Report] Hi"), TextDelta(" there.")]


async def test_claude_sdk_tool_start_waits_for_the_text_before_it():
    """The SDK runs a hook in its own task while the stream's messages wait in a buffer: a tool's start is told only
    once the consumer has taken every delta streamed ahead of the call."""
    from claude_agent_sdk import StreamEvent

    def event(**e):
        return StreamEvent("u", "s", e)

    class FakeClient:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            for text in ("[Conversation] One.", " Two."):
                yield event(type="content_block_delta", index=0, delta={"type": "text_delta", "text": text})
            yield event(type="content_block_start", index=1, content_block={"type": "tool_use", "id": "toolu_1"})
            await hook  # the CLI runs the tool after its PreToolUse hook answered

    events = Events()
    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FakeClient()
    provider._events = events
    data = {"tool_use_id": "toolu_1", "tool_name": "mcp__clark__memory_search", "tool_input": {}}
    hook = asyncio.create_task(provider._pre(data, "toolu_1", None))  # the SDK's reader got the hook first
    async for delta in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], events):
        for _ in range(5):
            await asyncio.sleep(0)  # the executor writes each delta (a database round) before taking the next
        events.log.append(("text", delta.text))
    assert events.log == [
        ("text", "[Conversation] One."),
        ("text", " Two."),
        ("started", "toolu_1", "memory_search", {}),
    ]


async def test_claude_sdk_drops_a_client_whose_turn_failed():
    """A dead CLI (e.g. exit 129) must not fail every later turn: the next turn connects anew from the transcript."""
    from claude_agent_sdk import CLIConnectionError

    closed = []

    class DeadClient:
        async def query(self, prompt):
            raise CLIConnectionError("Cannot write to terminated process (exit code: 129)")

        async def disconnect(self):
            closed.append(True)
            raise CLIConnectionError("already gone")  # a dead process may fail to disconnect too

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = DeadClient()
    user = [{"role": "user", "content": {"text": "hi"}}]
    with pytest.raises(TransientError):  # a CLI stream break moves the turn to the next entry
        [d async for d in provider.stream("s", user, [], Events())]
    assert provider._client is None and closed == [True]


async def test_claude_sdk_denies_what_allowed_tools_does_not_cover(monkeypatch):
    """The scrub forces the CLI's default permission mode; every ask it raises gets a deny."""
    from claude_agent_sdk import PermissionResultDeny

    seen = []

    class FakeClient:
        def __init__(self, options):
            seen.append(options)

        async def connect(self):
            pass

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", FakeClient)
    await claude_sdk.ClaudeSdkProvider("m", None, "ws")._connect("s", [])
    result = await seen[0].can_use_tool("Write", {"file_path": ".git/config"}, None)
    assert isinstance(result, PermissionResultDeny) and result.message == "Write is not permitted here."


async def _options(monkeypatch, tools):
    seen = []

    class FakeClient:
        def __init__(self, options):
            seen.append(options)

        async def connect(self):
            pass

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", FakeClient)
    await claude_sdk.ClaudeSdkProvider("m", None, "ws")._connect("s", tools)
    return seen[0]


def _spec(name: str, approval: bool = False) -> ToolSpec:
    async def handler(args):
        return ToolResult("ok")

    return ToolSpec(name, name, {"type": "object"}, handler, effect=True, approval=approval)


CLARK_ONLY = {
    "CronCreate",
    "CronDelete",
    "CronList",
    "ScheduleWakeup",
    "Monitor",
    "TaskStop",
    "Workflow",
    "SendMessage",
    "ListAgents",
    "PushNotification",
    "Skill",
}


async def test_claude_sdk_opens_each_builtin_where_its_clark_tool_would_run_unasked(monkeypatch):
    """D-EL: the shell and file built-ins stand for `bash`, WebSearch for `web_search`; each only without an approval.
    Sub-agents and tool search always; built-ins that would start work outside Clark's executor never."""
    memory = _spec("memory_search")
    opened = await _options(monkeypatch, [_spec("bash"), _spec("web_search"), memory])
    assert opened.tools == [
        "Task",
        "ToolSearch",
        "Bash",
        "PowerShell",
        "Read",
        "Write",
        "Edit",
        "NotebookEdit",
        "Glob",
        "Grep",
        "WebSearch",
    ]
    assert opened.allowed_tools == [*opened.tools, "mcp__clark__memory_search"]  # Clark's bash and search swapped out
    gated = await _options(monkeypatch, [_spec("bash", approval=True), _spec("web_search", approval=True)])
    assert gated.tools == ["Task", "ToolSearch"]
    assert gated.allowed_tools == ["Task", "ToolSearch", "mcp__clark__bash", "mcp__clark__web_search"]
    bare = await _options(monkeypatch, [])
    assert bare.tools == ["Task", "ToolSearch"] and not CLARK_ONLY & set(opened.tools)


async def test_claude_sdk_sub_agent_tool_start_does_not_wait_for_the_stream():
    """A sub-agent's calls never appear as top-level tool_use blocks, and its text is not streamed to the executor:
    its start is told at once instead of after TOOL_ORDER_SECONDS."""
    events = Events()
    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._events = events
    data = {"tool_use_id": "toolu_9", "tool_name": "Read", "tool_input": {"file_path": "a"}, "agent_id": "sub-1"}
    assert await asyncio.wait_for(provider._pre(data, "toolu_9", None), 1) == {}
    assert events.log == [("started", "toolu_9", "Read", {"file_path": "a"})]


def _failing_turn(failure: str):
    from claude_agent_sdk import AssistantMessage, ResultError, ResultMessage

    if failure == "result_error_limit":
        raise ResultError("exit 1", {"subtype": "success", "api_error_status": 429})
    if failure == "assistant_limit":
        return AssistantMessage(content=[], model="m", error="rate_limit")
    status = 429 if failure == "result_limit" else None
    return ResultMessage(
        subtype="error_during_execution",
        duration_ms=0,
        duration_api_ms=0,
        is_error=True,
        num_turns=1,
        session_id="s",
        api_error_status=status,
    )


@pytest.mark.parametrize("failure", ["result_is_error", "result_limit", "assistant_limit", "result_error_limit"])
async def test_claude_sdk_drops_the_client_on_every_failed_turn(failure):
    """Whatever ends a turn in failure, the next turn connects anew: the CLI may have exited after an error result."""
    closed = []

    class FailingClient:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield _failing_turn(failure)

        async def disconnect(self):
            closed.append(True)

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = FailingClient()
    with pytest.raises((LimitError, RuntimeError)):
        [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], Events())]
    assert provider._client is None and closed == [True]


async def test_every_adapter_reports_progress_for_keepalive(monkeypatch):
    """An item that carries no text still proves the connection lives (an empty chunk)."""
    from claude_agent_sdk import SystemMessage

    provider, _ = openai_provider(monkeypatch, [[{}]])  # one chunk with neither text nor calls
    events = Events()
    [d async for d in provider.stream("s", [], [], events)]
    assert events.beats == 1

    async def chunks():
        yield SimpleNamespace(candidates=None, usage_metadata=None)

    async def generate(**kwargs):
        return chunks()

    monkeypatch.setattr(gemini, "secret_or_limit", lambda credential: "key")
    provider = gemini.GeminiProvider("m", "k")
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate)))
    provider._key = "key"
    events = Events()
    [d async for d in provider.stream("s", [], [], events)]
    assert events.beats == 1

    class SdkClient:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield SystemMessage("init", {})

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = SdkClient()
    events = Events()
    [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], events)]
    assert events.beats == 1


# --- transient errors, one test per adapter

REQUEST = httpx.Request("POST", "http://x")


@pytest.mark.parametrize(
    "make",
    [
        lambda: openai.InternalServerError("m", response=httpx.Response(500, request=REQUEST), body=None),
        lambda: openai.APIConnectionError(request=REQUEST),
    ],
)
async def test_openai_transient_classified(monkeypatch, make):
    async def create(**kwargs):
        raise make()

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(openai_api.openai, "AsyncOpenAI", lambda **kw: client)
    monkeypatch.setattr(openai_api, "secret_or_limit", lambda credential: "key")
    with pytest.raises(TransientError):
        [d async for d in openai_api.OpenAiProvider("m", "k", None).stream("s", [], [], Events())]


async def test_gemini_transient_classified(monkeypatch):
    async def generate(**kwargs):
        raise genai_errors.ServerError(503, {"error": {"message": "overloaded"}})

    monkeypatch.setattr(gemini, "secret_or_limit", lambda credential: "key")
    provider = gemini.GeminiProvider("m", "k")
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate)))
    provider._key = "key"
    with pytest.raises(TransientError):
        [d async for d in provider.stream("s", [], [], Events())]


def _result(**fields):
    from claude_agent_sdk import ResultMessage

    base = {
        "subtype": "success",
        "duration_ms": 0,
        "duration_api_ms": 0,
        "is_error": False,
        "num_turns": 1,
        "session_id": "s",
    }
    return ResultMessage(**{**base, **fields})


@pytest.mark.parametrize("status", [500, 503, 529])
async def test_claude_sdk_transient_classified(status):
    closed = []

    class Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield _result(subtype="error_during_execution", is_error=True, api_error_status=status)

        async def disconnect(self):
            closed.append(True)

    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    provider._client = Client()
    with pytest.raises(TransientError):
        [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], Events())]
    assert provider._client is None and closed == [True]  # a failed turn still drops the client


async def test_claude_sdk_unknown_model_is_told_by_name():
    class Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):  # what the CLI answers for model "opus-5.5"
            yield _result(
                subtype="success",
                is_error=True,
                api_error_status=404,
                result="There's an issue with the selected model",
            )

        async def disconnect(self):
            pass

    provider = claude_sdk.ClaudeSdkProvider("opus-5.5", None, "ws")
    provider._client = Client()
    with pytest.raises(claude_sdk.BadModel, match="no model 'opus-5.5'.*anthropic/claude-opus-5-5"):
        [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], Events())]


# --- the usage meter, one test per adapter


async def test_openai_reports_usage(monkeypatch):
    usage = SimpleNamespace(
        prompt_tokens=20, completion_tokens=7, prompt_tokens_details=SimpleNamespace(cached_tokens=5)
    )
    provider, _ = openai_provider(monkeypatch, [[{"content": "hi"}, {"usage": usage}]])
    events = Events()
    [d async for d in provider.stream("s", [], [], events)]
    assert provider.kwargs_seen[0]["stream_options"] == {"include_usage": True}
    # prompt_tokens counts the cached ones too: input is the rest, so input + cache_read is the whole prompt
    assert events.usages == [("local", "qwen", Usage(15, 7, 5, 0))]


async def test_openai_server_without_usage_reports_none(monkeypatch):
    provider, _ = openai_provider(monkeypatch, [[{"content": "hi"}]])
    events = Events()
    [d async for d in provider.stream("s", [], [], events)]
    assert events.usages == []


async def test_gemini_reports_usage(monkeypatch):
    from google.genai import types

    part = types.Part(text="hi")
    meta = SimpleNamespace(
        prompt_token_count=100, candidates_token_count=8, thoughts_token_count=2, cached_content_token_count=40
    )

    async def chunks():
        yield SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))], usage_metadata=None)
        yield SimpleNamespace(candidates=None, usage_metadata=meta)  # the last chunk carries the totals

    async def generate(**kwargs):
        return chunks()

    monkeypatch.setattr(gemini, "secret_or_limit", lambda credential: "key")
    provider = gemini.GeminiProvider("flash", "k")
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate)))
    provider._key = "key"
    events = Events()
    [d async for d in provider.stream("s", [], [], events)]
    assert events.usages == [("google", "flash", Usage(60, 10, 40, 0))]  # thoughts are billed as output


async def test_claude_sdk_reports_usage():
    """F7: ResultMessage.usage sums every API call of the turn (docs: the result carries the accumulated total), so
    it is the turn's row. The context size is the last call's prompt, from the last top-level assistant message."""
    from claude_agent_sdk import AssistantMessage

    def usage(i, o, r, w):
        return {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": r, "cache_creation_input_tokens": w}

    class Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield AssistantMessage([], "m", usage=usage(10, 1, 100, 0))
            # a sub-agent's: not the context
            yield AssistantMessage([], "m", usage=usage(4, 1, 500, 50), parent_tool_use_id="sub")
            yield AssistantMessage([], "m", usage=usage(2, 1, 150, 8))
            yield _result(usage=usage(12, 30, 250, 8))

    provider = claude_sdk.ClaudeSdkProvider("opus", None, "ws")
    provider._client = Client()
    events = Events()
    [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], events)]
    assert events.usages == [("anthropic", "opus", Usage(12, 30, 250, 8, context=2 + 150 + 8))]


async def test_cancelled_sdk_turn_keeps_client(monkeypatch):
    """A turn cut while a tool runs is interrupted, not disconnected. The next turn drains what
    is left of the cut response (never yielded) and goes on in the same session."""
    from claude_agent_sdk import AssistantMessage, StreamEvent, TextBlock

    connects, interrupts = [], []
    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    events = Events()

    def event(**e):
        return StreamEvent("u", "s", e)

    def text(t):
        return event(type="content_block_delta", index=0, delta={"type": "text_delta", "text": t})

    class Client:
        def __init__(self, options):
            connects.append(self)
            self.turn, self.cut, self.pending, self.hang = 0, False, [], asyncio.Event()

        async def connect(self):
            pass

        async def disconnect(self):
            raise AssertionError("a cut turn must not disconnect the client")

        async def query(self, prompt):
            self.turn += 1
            if self.turn == 2:
                self.pending += [text("fresh"), _result()]

        async def receive_response(self):
            if self.turn == 1 and not self.cut:
                yield text("said")
                yield event(type="content_block_start", index=1, content_block={"type": "tool_use", "id": "t1"})
                await events.started("t1", "bash", {})  # the tool runs; the stream waits for it
                await self.hang.wait()
            while self.pending:
                msg = self.pending.pop(0)
                yield msg
                if hasattr(msg, "subtype"):  # a ResultMessage ends the response
                    return

        async def interrupt(self):
            interrupts.append(1)
            self.cut = True
            self.pending += [
                AssistantMessage([TextBlock("late")], "m"),
                text("late text"),
                _result(terminal_reason="aborted_tools"),
            ]
            await provider._failed({"tool_use_id": "t1", "tool_name": "Bash", "error": "interrupted"}, None, None)

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", Client)
    first = []

    async def turn_one():
        async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], events):
            first.append(d)

    task = asyncio.create_task(turn_one())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert first == [TextDelta("said")] and len(interrupts) == 1
    # F11: the call in flight when the turn was cut ended recorded (the CLI's PostToolUseFailure): none is left open
    assert events.log[-1] == ("finished", "t1", "bash", "Tool failed: interrupted")
    user = [
        {"role": "user", "content": {"text": "hi"}},
        {"role": "assistant", "content": {"text": "said"}},
        {"role": "user", "content": {"text": "go on"}},
    ]
    beats = events.beats
    second = [d async for d in provider.stream("s", user, [], events)]
    assert events.beats - beats == 5  # the three drained messages count as signs of life, as the turn's two do
    assert len(connects) == 1 and len(interrupts) == 1  # the same session, interrupted once
    assert second == [TextDelta("fresh"), TurnEnd()]  # the leftovers of the cut response were drained, not yielded


async def test_sdk_prepare_drains_cut_turn():
    """D-DZ: `prepare` reads a cut turn's leftovers during the owner's pause; the next stream sends its
    query at once."""
    calls = []
    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")

    class Client:
        def __init__(self):
            self.pending = [_result(terminal_reason="aborted_tools")]  # what the CLI still sends after the interrupt

        async def query(self, prompt):
            calls.append("query")
            self.pending = [_result()]

        async def receive_response(self):
            calls.append("receive")
            while self.pending:
                yield self.pending.pop(0)

    provider._client, provider._drain = Client(), True  # a cut turn: interrupted, its result still to come
    await provider.prepare()
    assert calls == ["receive"] and not provider._drain
    await provider.prepare()  # nothing pending: a no-op
    assert calls == ["receive"]
    user = [{"role": "user", "content": {"text": "hi"}}]
    assert [d async for d in provider.stream("s", user, [], Events())] == [TurnEnd()]
    assert calls == ["receive", "query", "receive"]  # the query went out first: no drain was left for the stream


async def test_local_requests_ask_for_prompt_progress_and_such_chunks_beat_without_text(monkeypatch):
    """Llama-server streams `prompt_progress` chunks (empty delta) while it prefills; they count as progress."""
    prefill = [{}, {}, {}]  # three chunks with neither text nor calls, as llama-server sends them during prefill
    provider, _ = openai_provider(monkeypatch, [[*prefill, {"content": "hi"}]])
    events = Events()
    deltas = [d async for d in provider.stream("s", [], [], events)]
    assert provider.kwargs_seen[0]["extra_body"] == {"return_progress": True}
    assert events.beats == 4
    assert [d.text for d in deltas if isinstance(d, TextDelta)] == ["hi"]  # no progress chunk reached the answer

    provider, _ = openai_provider(monkeypatch, [[{"content": "x"}]])
    provider.local = False  # a cloud OpenAI call never sends the llama-server field
    [d async for d in provider.stream("s", [], [], Events())]
    assert "extra_body" not in provider.kwargs_seen[0]


def test_agent_start_imports_no_provider_sdk():
    """A provider SDK is imported only when an Agent's model chain names it (not reproduced on main: guard)."""
    code = (
        "import sys, clark.agent.__main__\n"
        "print([m for m in ('openai', 'google.genai', 'claude_agent_sdk', 'codex_cli_bin') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120).stdout
    assert out.strip() == "[]"


def test_claude_codes_windows():
    raw = {
        "unifiedWindows": {
            "five_hour": {"utilization": 0.624, "resetsAt": 1798012800},
            "seven_day": {"utilization": 1.02},
            "seven_day_overage_included": {"utilization": 0.5},
        }
    }
    assert claude_sdk.windows(raw) == {
        "five_hour": {"percent": 62, "resets_at": "2026-12-23T08:00:00+00:00"},
        "week": {"percent": 102, "resets_at": None},
    }
    for other in (
        {},
        {"unifiedWindows": None},
        {"unifiedWindows": "x"},
        {"unifiedWindows": {"five_hour": {"utilization": "x"}, "seven_day": 3}},
    ):
        assert claude_sdk.windows(other) == {}  # an internal field of the CLI: anything unexpected is no reading
    good = {"utilization": 0.1}
    for bad in (
        3,
        {},
        {"utilization": float("nan")},
        {"utilization": float("inf")},
        {"utilization": -1},
        {"utilization": 0.5, "resetsAt": 1798012800000},
        {"utilization": 0.5, "resetsAt": "soon"},
    ):
        raw = {"unifiedWindows": {"five_hour": bad, "seven_day": good}}
        assert claude_sdk.windows(raw) == {"week": {"percent": 10, "resets_at": None}}, bad


async def test_claude_sdk_keeps_the_windows_of_a_rate_limit_event():
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo

    class Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            raw = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.25, "resetsAt": 1798012800}}}
            yield RateLimitEvent(RateLimitInfo("allowed", raw=raw), "u", "s")
            yield _result()

    provider = claude_sdk.ClaudeSdkProvider("opus", None, "ws")
    provider._client = Client()
    [d async for d in provider.stream("s", [{"role": "user", "content": {"text": "hi"}}], [], Events())]
    assert provider.windows == {"five_hour": {"percent": 25, "resets_at": "2026-12-23T08:00:00+00:00"}}


def _tool(name, description="d", approval=False):
    async def handler(args):
        return ToolResult("ok")

    return ToolSpec(name, description, {"type": "object"}, handler, effect=False, approval=approval)


async def test_sdk_connects_again_when_the_tools_changed(monkeypatch):
    """D-FR: a tool the owner accepts while the conversation lives reaches the next turn. The same tools, made anew with
    new handlers, keep the session."""
    offered, closed = [], []

    class Client:
        def __init__(self, options):
            offered.append([t for t in options.allowed_tools if t.startswith("mcp__")])

        async def connect(self):
            pass

        async def disconnect(self):
            closed.append(1)

        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield _result()

    monkeypatch.setattr(claude_sdk, "ClaudeSDKClient", Client)
    provider = claude_sdk.ClaudeSdkProvider("m", None, "ws")
    tools = [_tool("a")]  # the executor changes this one list in place (`sync_tools`)
    user = [{"role": "user", "content": {"text": "hi"}}]

    async def turn(*now):
        tools[:] = now
        assert [d async for d in provider.stream("s", user, tools, Events())] == [TurnEnd()]

    await turn(_tool("a"))
    await turn(_tool("a"))
    assert offered == [["mcp__clark__a"]] and not closed
    await turn(_tool("a"), _tool("mcp__srv__new"))
    assert offered[1:] == [["mcp__clark__a", "mcp__clark__mcp__srv__new"]] and len(closed) == 1
    await turn(_tool("a", "another description"), _tool("mcp__srv__new"))
    assert len(offered) == 3


async def test_gemini_broken_connection_is_transient(monkeypatch):
    """A dropped connection is no APIError; the chain tries again only for a TransientError."""

    def refuse(request):
        raise httpx2.ReadError("connection reset")

    monkeypatch.setattr(gemini, "secret_or_limit", lambda credential: "key")
    provider = gemini.GeminiProvider("m", "k")
    provider._key = "key"
    provider._client = genai.Client(
        api_key="key",
        http_options=genai_types.HttpOptions(
            httpx_async_client=httpx2.AsyncClient(transport=httpx2.MockTransport(refuse))
        ),
    )
    user = [{"role": "user", "content": {"text": "hi"}}]
    with pytest.raises(TransientError, match="ReadError"):
        [d async for d in provider.stream("s", user, [], Events())]


async def test_sdk_drops_a_session_whose_cut_turn_never_ends(monkeypatch):
    monkeypatch.setattr(claude_sdk, "DRAIN_SECONDS", 0.05)
    provider, closed = claude_sdk.ClaudeSdkProvider("m", None, "ws"), []

    class Client:
        async def receive_response(self):
            await asyncio.Event().wait()  # the CLI hangs: no result after the interrupt
            yield

        async def disconnect(self):
            closed.append(True)

    provider._client, provider._drain = Client(), True
    await asyncio.wait_for(provider.prepare(), 2)
    assert closed == [True] and provider._client is None and not provider._drain


async def test_claude_sdk_reads_a_tool_result_over_a_mebibyte(monkeypatch):
    """The CLI writes a whole tool result (an image, a large file) as one line; the SDK's own limit is 1 MiB."""
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    async def stdout():
        line = json.dumps({"type": "user", "data": "a" * 3 * 2**20}) + "\n"
        for i in range(0, len(line), 2**16):
            yield line[i : i + 2**16]

    class Process:
        returncode = 0

        async def wait(self):
            return 0

    options = await _options(monkeypatch, [])
    options.cli_path = "claude"  # nothing is started
    transport = SubprocessCLITransport(prompt="", options=options)
    monkeypatch.setattr(transport, "_process", Process())
    monkeypatch.setattr(transport, "_stdout_stream", stdout())
    (message,) = [m async for m in transport.read_messages()]
    assert len(message["data"]) == 3 * 2**20
