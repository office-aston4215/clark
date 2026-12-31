"""Claude through the Agent SDK: the entry's credential is a subscription token (`"auth": "oauth"`) or an API key."""

import asyncio
import base64
import json
import logging
import warnings
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from claude_agent_sdk import (
    AssistantMessage,
    CanUseToolShadowedWarning,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    CLIConnectionError,
    HookJSONOutput,
    HookMatcher,
    PermissionResultDeny,
    ProcessError,
    RateLimitEvent,
    ResultError,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolAnnotations,
    ToolPermissionContext,
    create_sdk_mcp_server,
    tool,
)

from clark.common.text import printable
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.providers.base import (
    DRAIN_SECONDS,
    BadModel,
    ContextFull,
    Delta,
    LimitError,
    TextDelta,
    ThinkingDelta,
    ToolEvents,
    TransientError,
    TurnEnd,
    Usage,
    invoke,
    offered,
    parallel,
    secret_or_limit,
    session_prompt,
    sign,
    status_limit,
    unasked,
)

log = logging.getLogger(__name__)

MAKER = "claude_sdk"  # tags the signatures this adapter stores (base.sign)
SERVER = "clark"
PREFIX = f"mcp__{SERVER}__"
LIMIT_STATUSES = {401, 402, 403, 429}
LIMIT_ERRORS = {"rate_limit", "billing_error", "authentication_failed"}
SERVER_ERROR_FROM = 500  # an API status from here up is the service's failure, not the entry's limit (529 too)
# A tool's start waits at most this long for the turn to reach the call in the stream (`_pre`); past it, it goes on
# and logs. The CLI's own hook limit is longer.
TOOL_ORDER_SECONDS = 10
# The longest line read from the CLI: a tool result comes as one, twice over (the block and the tool's own record).
# The SDK's default, 1 MiB, ended the run on an image; the Messages API takes no request over 32 MB.
LINE_MAX_BYTES = 64 * 2**20
BASH_TIMEOUT_MS = "2147483647"  # 2**31 - 1: the largest delay a JS timer takes (D-AE)
# The whole text of the CLI's assistant message (error kind `invalid_request`) when the request does not fit the
# window. Checked in the bundled CLI 2.1.337; the SDK 0.2.190 does not carry the typed `error_kind` field.
PROMPT_TOO_LONG = "Prompt is too long"
WINDOWS = {"five_hour": "five_hour", "seven_day": "week"}


def windows(raw: dict) -> dict[str, dict]:
    """A subscription's use from a `rate_limit_event`: `unifiedWindows`, which the CLI fills from the answer's headers
    and calls internal, so a window that cannot be read is no reading. The rest of the plan's limits (a month) do not
    exist."""
    out = {}
    for name, span in WINDOWS.items():
        try:
            w = raw["unifiedWindows"][name]
            percent, at = round(w["utilization"] * 100), w.get("resetsAt")
            if percent >= 0:  # a negative one would fail the write of the good window beside it
                out[span] = {
                    "percent": percent,
                    "resets_at": datetime.fromtimestamp(at, UTC).isoformat() if at else None,
                }
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError):
            pass
    return out


# D-EL: the CLI's built-ins Clark opens, each where the Clark tool it stands for would run without the owner's approval.
ALWAYS = ["Task", "ToolSearch"]  # sub-agents (with this session's tools) and deferred tool loading
# For `bash`. A shell already reaches every file, so the file built-ins open no new boundary; without a shell, files
# stay behind Clark's file tools and `permissions.paths`. PowerShell shares Bash's timeout settings (D-AE).
SHELL = ["Bash", "PowerShell", "Read", "Write", "Edit", "NotebookEdit", "Glob", "Grep"]
SEARCH = ["WebSearch"]  # for `web_search`; Clark's `web_fetch` stays (guarded, fenced, audited, parses documents)
SWAPPED = {"bash": SHELL, "web_search": SEARCH}
# Never opened: CronCreate, CronDelete, CronList, ScheduleWakeup, Monitor, TaskStop, Workflow, SendMessage, ListAgents
# and PushNotification start work or turns outside Clark's executor; EnterWorktree, ExitWorktree, DesignSync,
# ReportFindings, McpTaskCheck and Skill serve the Claude apps.


# Intended: the whole-tool `allowed_tools` entries run without asking; only the rest reach `_deny`.
warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)


async def _deny(tool_name: str, tool_input: dict, context: ToolPermissionContext) -> PermissionResultDeny:
    """Every call not pre-approved by `allowed_tools` (a protected path, a tool this Agent lacks) is denied."""
    return PermissionResultDeny(message=f"{tool_name} is not permitted here.")


def _call_key(name: str, args: dict) -> str:
    return name + "\0" + json.dumps(args, sort_keys=True, ensure_ascii=False)


def _sdk_tool(spec: ToolSpec, outcomes: dict[str, list[ToolResult]]):
    """The SDK's in-process server keeps only `content` and `is_error` of a handler's answer (no `_meta`), so the
    structured outcome stays here for `_post`, keyed by the call's name and arguments (the hook's `tool_input`).
    The model sees the text alone, without an error flag, as before structured outcomes existed."""

    async def handler(args: dict) -> dict:
        result = await invoke(spec.handler, spec.name, args)
        # ponytail: identical parallel calls share a key; their outcomes are matched in order, not by call id
        outcomes.setdefault(_call_key(spec.name, args), []).append(result)
        return {"content": [{"type": "text", "text": result.text}]}

    # The CLI runs a tool's calls at once only when it is marked read-only; unmarked, one after another.
    hints = ToolAnnotations(readOnlyHint=True) if parallel(spec) else None
    return tool(spec.name, spec.description, spec.schema, hints)(handler)


def _prompt_tokens(u: dict) -> int:
    return sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _usage(u: dict, context: int | None) -> Usage:
    """The CLI's usage dict (the API's field names); `context` is the last call's prompt size when known."""
    return Usage(
        u.get("input_tokens") or 0,
        u.get("output_tokens") or 0,
        u.get("cache_read_input_tokens") or 0,
        u.get("cache_creation_input_tokens") or 0,
        context,
    )


def _text_of(msg: AssistantMessage) -> str:
    return "".join(b.text for b in msg.content if isinstance(b, TextBlock)).strip()


def _builtins(tools: list[ToolSpec]) -> tuple[list[str], list[ToolSpec]]:
    """(the CLI built-ins this Agent gets, the Clark tools Clark's own server still serves)."""
    native = unasked(tools, SWAPPED)
    builtin = ALWAYS + [b for name, group in SWAPPED.items() if name in native for b in group]
    return builtin, [t for t in tools if t.name not in native]


def _clark_name(sdk_name: str) -> str:
    return "bash" if sdk_name == "Bash" else sdk_name.removeprefix(PREFIX)


def _text(response) -> str:
    """A PostToolUse `tool_response` as text (MCP tools answer with a list of content blocks)."""
    if isinstance(response, str):
        return response
    if isinstance(response, list) and all(isinstance(b, dict) and "text" in b for b in response):
        return "".join(b["text"] for b in response)
    return json.dumps(response, ensure_ascii=False, default=str)


def _prompt(text: str, new: list[dict]):
    """The query input: the text, or (with a screenshot among the new items) one streamed user message of
    content blocks, as the Agent SDK takes images (Anthropic base64 image blocks)."""
    images = [i["content"]["image"] for i in new if i["content"].get("image")]
    if not images:
        return text
    blocks = [{"type": "text", "text": text}] + [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": i["media_type"], "data": base64.b64encode(i["data"]).decode()},
        }
        for i in images
    ]

    async def once():
        yield {"type": "user", "message": {"role": "user", "content": blocks}, "parent_tool_use_id": None}

    return once()


class ClaudeSdkProvider:
    """One SDK session per provider instance.

    The first turn starts a client whose first message is the rendered transcript. Later turns send only the
    new input. ChainSession drops this instance whenever another entry served turns in between, so a session is
    never reused once the stored transcript holds turns it has not seen.
    """

    def __init__(
        self, model: str, credential: str | None, workspace: str | None, auth: str | None = None, cache_1h: bool = False
    ):
        if not workspace:
            raise ValueError("anthropic needs the agent workspace as its cwd")
        if auth not in (None, "oauth"):
            raise ValueError(f"claude_sdk auth must be 'oauth' or absent, not {auth!r}")
        self.model, self.credential, self.workspace, self.auth = model, credential, workspace, auth
        self.cache_1h = cache_1h  # Core's conversation lasts: its prompt cache keeps for an hour, not five minutes
        self._client: ClaudeSDKClient | None = None
        self._key: str | None = None  # the key the live session was connected with
        self._offered: dict[str, tuple] = {}  # the tools it was connected with
        self._drain = False  # a cut turn's response is still to be read away before the next query
        self._events: ToolEvents | None = None
        # Tool use id -> set when the turn's consumer reaches the call's block in the stream. The SDK runs each hook
        # in its own task while the stream's messages wait in a buffer, so a tool's start could otherwise be told
        # before the text said ahead of the call has gone through the executor.
        self._reached: dict[str, asyncio.Event] = {}
        self._outcomes: dict[str, list[ToolResult]] = {}  # _sdk_tool -> _post
        self._streamed = ""  # text already yielded from partial events, cleared by the frame that repeats it
        self.windows: dict[str, dict] = {}  # what the CLI said of the plan's limits; the chain takes it

    @property
    def events(self) -> ToolEvents:
        assert self._events is not None, "set by stream()"
        return self._events

    async def _pre(self, data, tool_use_id, context) -> HookJSONOutput:
        """A call whose start cannot be recorded (outside a run, the DB down) is denied, with the reason."""
        call_id = data["tool_use_id"]
        try:
            # A sub-agent's call (`agent_id` set) is never a top-level block, and its text never reaches the
            # executor: there is nothing to wait for.
            if not data.get("agent_id"):
                try:
                    async with asyncio.timeout(TOOL_ORDER_SECONDS):
                        await self._reached.setdefault(call_id, asyncio.Event()).wait()
                except TimeoutError:
                    log.warning("tool call %s started before the stream reached it", call_id)
                finally:
                    self._reached.pop(call_id, None)
            await self.events.started(call_id, _clark_name(data["tool_name"]), data["tool_input"])
        except Exception as e:  # noqa: BLE001 - every failure becomes the deny reason the model sees
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": str(e),
                }
            }
        return {}

    async def _post(self, data, tool_use_id, context) -> HookJSONOutput:
        name = _clark_name(data["tool_name"])
        queued = self._outcomes.get(_call_key(name, data.get("tool_input") or {}))
        # a tool of the CLI's own (Bash) has no outcome here: its text, its effect unknown
        result = queued.pop(0) if queued else ToolResult(_text(data["tool_response"]))
        await self.events.finished(data["tool_use_id"], name, result)
        return {}

    async def _failed(self, data, tool_use_id, context) -> HookJSONOutput:
        await self.events.finished(
            data["tool_use_id"],
            _clark_name(data["tool_name"]),
            failure(f"Tool failed: {data['error']}", "sdk_tool_error"),
        )
        return {}

    def _unstreamed(self, msg: AssistantMessage) -> str:
        """The frame's text that no partial event carried. Text normally arrives as `text_delta` events, but a
        response that came without them (the CLI's non-streaming fallback) has the frame as its only copy: without
        this, Core's answer and its marker would be dropped, and Core would be told the owner saw nothing."""
        full = "".join(b.text for b in msg.content if isinstance(b, TextBlock))
        streamed, self._streamed = self._streamed, ""
        if full.startswith(streamed):
            return full[len(streamed) :]
        # Not the text that streamed: what the owner already got stands, rather than risk saying it twice.
        log.warning("the assistant frame's text is not what streamed; keeping the streamed text")
        return ""

    async def _connect(self, system: str, tools: list[ToolSpec]) -> ClaudeSDKClient:
        # The CLI keeps credentials for its own API calls and strips them from what it starts (Bash, hooks,
        # stdio MCP servers), so a command the model runs cannot read the key or token. With the scrub set, the CLI
        # forces permission mode "default" (no "dontAsk"): a call `allowed_tools` does not pre-approve would "ask",
        # so `_deny` answers every such ask with a deny, as dontAsk did.
        env = {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}
        # D-Z, D-AE: no Bash time limit the owner did not ask for. The CLI has no unlimited setting (defaults
        # 120000 ms, max 600000 ms), so both are the largest safe value; a JS timer overflows above it.
        env |= {"BASH_DEFAULT_TIMEOUT_MS": BASH_TIMEOUT_MS, "BASH_MAX_TIMEOUT_MS": BASH_TIMEOUT_MS}
        # The CLI's own compaction would cut the conversation behind Clark's back: Clark replaces the segment itself
        # (segments.py), from its own record. The CLI reports `isAutoCompactEnabled` false with this set.
        env["DISABLE_AUTO_COMPACT"] = "1"
        if (
            self.cache_1h
        ):  # the CLI's prompt-cache breakpoints get ttl 1h (its own setting text: "unless ENABLE_PROMPT_CACHING_1H=1")
            env["ENABLE_PROMPT_CACHING_1H"] = "1"
        if self.credential:
            key = self._key = secret_or_limit(self.credential)
            # "auth": "oauth" marks a subscription token from `claude setup-token`; otherwise an API key.
            # An inherited API key or auth token outranks the OAuth token; the CLI reads an empty value as unset.
            if self.auth == "oauth":
                env.update(CLAUDE_CODE_OAUTH_TOKEN=key, ANTHROPIC_API_KEY="", ANTHROPIC_AUTH_TOKEN="")
            else:
                env["ANTHROPIC_API_KEY"] = key
        # A built-in cannot wait for the owner: a tool listed for approval stays Clark's, in the in-process server.
        builtin, clark_tools = _builtins(tools)
        options = ClaudeAgentOptions(
            model=self.model,
            system_prompt=system,
            tools=builtin,  # only the built-ins the agent is permitted (D-EL); the rest are not loaded at all
            allowed_tools=builtin + [PREFIX + t.name for t in clark_tools],
            mcp_servers={
                SERVER: create_sdk_mcp_server(SERVER, tools=[_sdk_tool(t, self._outcomes) for t in clark_tools])
            },
            strict_mcp_config=True,
            can_use_tool=_deny,
            setting_sources=[],
            include_partial_messages=True,
            cwd=self.workspace,
            env=env,
            max_buffer_size=LINE_MAX_BYTES,
            # Every tool, Clark's and the SDK's own Bash, is reported to the executor with its result.
            hooks={
                # A tool never runs without its started record: `_pre` denies when `started` fails, and
                # "block" covers a hook that fails anyway (a timeout).
                "PreToolUse": [HookMatcher(hooks=[self._pre], on_failure="block")],
                "PostToolUse": [HookMatcher(hooks=[self._post])],
                "PostToolUseFailure": [HookMatcher(hooks=[self._failed])],
            },
        )
        client = ClaudeSDKClient(options=options)
        try:
            await client.connect()
        except BaseException:
            await client.disconnect()
            raise
        return client

    async def aclose(self) -> None:
        self._drain = False
        if self._client:
            client, self._client = self._client, None
            await client.disconnect()

    async def _drop(self) -> None:
        """Forgets a client whose turn failed; a dead process may fail to disconnect, which is only logged."""
        try:
            await self.aclose()
        except ClaudeSDKError as e:
            log.warning("closing the failed Claude Code session failed: %s", type(e).__name__)  # stderr stays out

    async def stream(
        self, system: str, transcript: list[dict], tools: list[ToolSpec], events: ToolEvents
    ) -> AsyncIterator[Delta]:
        self._events = events
        self._reached.clear()  # a call reached whose hook never ran (the CLI refused it) is not kept
        self._outcomes.clear()
        self._streamed = ""  # a cut turn's leftovers are drained, never yielded: its text counts for no frame here
        rekeyed = self.credential and self._client and secret_or_limit(self.credential) != self._key
        if rekeyed or self._offered != offered(tools):
            await self.aclose()  # another value or other tools: reconnect; the transcript restores the conversation
        await self.prepare()  # a no-op when Core's warm-up already drained
        prompt, new = session_prompt(transcript, fresh=self._client is None)
        if self._client is None:
            self._client = await self._connect(system, tools)
            self._offered = offered(tools)
        reset_at = None
        context = None  # the last top-level call's prompt size
        sent = finished = False
        try:
            await self._client.query(_prompt(prompt, new))
            sent = True
            async for msg in self._client.receive_response():
                events.progress()  # a message of any kind
                if isinstance(msg, StreamEvent):
                    event = msg.event
                    block = event.get("content_block") or {}
                    if event.get("type") == "content_block_start" and block.get("type") == "tool_use":
                        # Every delta before the call went through the consumer: its start may be told (`_pre`).
                        self._reached.setdefault(block["id"], asyncio.Event()).set()
                    if (
                        msg.parent_tool_use_id is None
                        and event.get("type") == "content_block_delta"
                        and event["delta"].get("type") == "text_delta"
                    ):
                        self._streamed += event["delta"]["text"]
                        yield TextDelta(event["delta"]["text"])
                elif isinstance(msg, RateLimitEvent):
                    info = msg.rate_limit_info
                    self.windows |= windows(info.raw)
                    if info.status == "rejected" and info.resets_at:
                        reset_at = datetime.fromtimestamp(info.resets_at, UTC)
                elif isinstance(msg, AssistantMessage):
                    if msg.error in LIMIT_ERRORS:
                        raise LimitError(
                            reset_at, f"claude_sdk: {msg.error}", broken=msg.error == "authentication_failed"
                        )
                    if msg.error == "server_error":
                        raise TransientError("claude_sdk: server_error")
                    if msg.error == "invalid_request" and _text_of(msg) == PROMPT_TOO_LONG:
                        raise ContextFull("claude_sdk: Prompt is too long")
                    if msg.parent_tool_use_id is None:
                        if u := msg.usage:  # a call's own prompt; ResultMessage.usage sums the whole turn
                            context = _prompt_tokens(u)
                        for block in msg.content:
                            if isinstance(block, ThinkingBlock):
                                # A whole block: always signed, so it ends here even with an empty signature.
                                # Its signature is bound to this SDK session; no adapter sends it back.
                                yield ThinkingDelta(block.thinking, sign(MAKER, block.signature))
                        if rest := self._unstreamed(msg):  # text no partial event carried
                            yield TextDelta(rest)
                elif isinstance(msg, ResultMessage):
                    if u := msg.usage:  # F7: summed over the turn's calls (tokens spent also on a failed turn)
                        await events.usage("anthropic", self.model, _usage(u, context))
                    if msg.is_error:
                        if (msg.result or "").strip() == PROMPT_TOO_LONG:
                            raise ContextFull("claude_sdk: Prompt is too long")
                        raise self._status_error(msg.api_error_status, reset_at) or RuntimeError(
                            f"claude_sdk turn failed: {msg.subtype} {msg.api_error_status} {msg.errors}"
                        )
                    finished = True
                    yield TurnEnd()
        # Every failed turn drops the client: the CLI may have exited after an error result, or died (exit 129). The
        # next turn connects anew and restores the conversation from the transcript.
        except ResultError as e:
            await self._drop()
            if error := self._status_error(e.api_error_status, reset_at):
                raise error from e
            raise
        except (CLIConnectionError, ProcessError) as e:  # the CLI's stream broke or its process died
            await self._drop()
            raise TransientError(f"claude_sdk: {type(e).__name__}") from e  # not its message: that may hold stderr
        except (LimitError, TransientError, ContextFull, BadModel, RuntimeError, ClaudeSDKError):
            await self._drop()
            raise
        except (asyncio.CancelledError, GeneratorExit):
            # The executor stopped the turn (or its consumer did): the session is fine. Interrupt the CLI's turn and
            # keep the client; the next stream drains what the cut turn still sends.
            if not finished:
                await self._cut(sent)
            raise

    def _status_error(self, status: int | None, reset_at: datetime | None) -> Exception | None:
        """A failed turn's API status as the chain's error; None when it says nothing the chain acts on."""
        if status in LIMIT_STATUSES:
            return status_limit(status, reset_at, f"claude_sdk: HTTP {status}")
        if status == 404:
            return BadModel(
                f"Anthropic has no model '{printable(self.model, newlines=False)}' for this key (HTTP 404); "
                "set one such as anthropic/claude-opus-5-5 on the Agents page."
            )
        if status is not None and status >= SERVER_ERROR_FROM:
            return TransientError(f"claude_sdk: HTTP {status}")
        return None

    async def prepare(self) -> None:
        """The last turn was cut: the CLI still sends the rest of that response, ending in its result. Read it away,
        so none of it is taken for the next turn's answer. A read that fails ends the session. Called by `stream`, and
        earlier by Core's warm-up during the owner's pause (D-DZ)."""
        if not (self._drain and self._client):
            return
        try:
            async with asyncio.timeout(DRAIN_SECONDS) as silence:
                async for _ in self._client.receive_response():
                    silence.reschedule(asyncio.get_running_loop().time() + DRAIN_SECONDS)
                    if self._events:
                        self._events.progress()  # the cut turn's leftovers still prove the CLI lives
            self._drain = False
        except (ClaudeSDKError, TimeoutError):
            log.warning("draining the cut turn failed; the session is dropped")
            await self._drop()

    async def _cut(self, sent: bool) -> None:
        """Ends the turn the CLI is running. Before the query went out there is nothing to interrupt and the
        client's state is unknown: it is dropped instead."""
        client = self._client
        if client is None:
            return
        if not sent:
            await asyncio.shield(self._drop())
            return
        self._drain = True  # a result follows the interrupt; the next turn reads it first
        try:
            await asyncio.shield(client.interrupt())
        except Exception:  # noqa: BLE001 - a CLI that cannot be interrupted is gone: the next turn starts anew
            log.warning("interrupting the Claude Code session failed; it is dropped")
            await asyncio.shield(self._drop())
