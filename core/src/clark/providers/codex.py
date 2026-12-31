"""Every `openai` key without a `base_url` through `codex app-server` (D-EK): a ChatGPT subscription (kind
`token`, signed in through its CODEX_HOME) or an API key (handed over at connect).

Clark speaks the app-server's JSON-RPC over stdio itself (protocol v2, Codex 0.179.0). The official Python SDK answers
the server's requests synchronously on its reader thread, which would stall the stream for as long as a Clark tool
runs; here a tool call is an ordinary item of the stream, answered whenever its tool ends.
"""

import asyncio
import base64
import json
import logging
import os
from asyncio.subprocess import PIPE, Process
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from clark.kernel.keys import SIGNED_IN, codex_env, write_codex_config
from clark.kernel.proc import kill_on_close_job
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.providers.base import (
    DRAIN_SECONDS,
    ContextFull,
    Delta,
    LimitError,
    TextDelta,
    ThinkingDelta,
    ToolEvents,
    TransientError,
    TurnEnd,
    Usage,
    offered,
    run_tool,
    secret_or_limit,
    session_prompt,
    unasked,
)

log = logging.getLogger(__name__)

LINE_LIMIT = 1 << 26  # one JSON-RPC message per line; a screenshot travels inside one
CLOSE_SECONDS = 3  # an app-server that has not exited this long after its input ended is killed


class Transport(Protocol):
    async def send(self, msg: dict) -> None: ...
    async def recv(self) -> dict: ...
    async def close(self) -> None: ...


class AppServer:
    """The `codex app-server` child of one provider, its CODEX_HOME the key's folder."""

    def __init__(self, proc: Process, job=None):
        self.proc = proc
        self.job = job  # Windows: the job object everything the app-server starts joins
        self._writing = asyncio.Lock()  # a tool's answer and a request may be written at once

    @classmethod
    async def start(cls, home: Path, cwd: str, store: str = "file") -> "AppServer":
        from codex_cli_bin import bundled_codex_path

        write_codex_config(home, store)  # Clark's settings, whatever the folder held
        # The key travels over stdin only; the log holds Codex's own diagnostics, overwritten at each start.
        with (home / "app-server.log").open("wb") as stderr:
            proc = await asyncio.create_subprocess_exec(
                str(bundled_codex_path()),
                "app-server",
                "--listen",
                "stdio://",
                stdin=PIPE,
                stdout=PIPE,
                stderr=stderr,
                cwd=cwd,
                env=codex_env(home),
                limit=LINE_LIMIT,
            )
        if os.name != "nt":
            return cls(proc)  # ponytail: elsewhere only the app-server is ended; a process group when Clark runs there
        try:  # before any turn, so every command it runs later joins the job
            return cls(proc, kill_on_close_job(proc.pid))
        except BaseException:
            proc.kill()  # fail closed: commands that would outlive Clark are not started
            await proc.wait()
            raise

    async def send(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        async with self._writing:
            try:
                self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
                await self.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as e:
                raise TransientError("codex: app-server input closed") from e

    async def recv(self) -> dict:
        assert self.proc.stdout is not None
        try:
            line = await self.proc.stdout.readline()
        except (ValueError, ConnectionResetError) as e:  # ValueError: a line over LINE_LIMIT
            raise TransientError(f"codex: app-server output broke ({type(e).__name__})") from e
        if not line:
            raise TransientError("codex: app-server closed its output")
        try:
            return json.loads(line)
        except json.JSONDecodeError as e:
            raise TransientError("codex: app-server sent a line that is not JSON") from e

    async def close(self) -> None:
        """Ends the input (the app-server exits at EOF), kills it after CLOSE_SECONDS, then closes the job: the
        commands unified exec left running (D-Z: they have no timeout) end with it. A close cancelled while it waits
        still kills and closes the job."""
        try:
            if self.proc.returncode is None:
                if self.proc.stdin is not None:
                    self.proc.stdin.close()
                try:
                    async with asyncio.timeout(CLOSE_SECONDS):
                        await self.proc.wait()
                except TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()
        finally:
            if self.proc.returncode is None:  # cancelled mid-wait
                try:  # the job closes regardless
                    self.proc.kill()
                except ProcessLookupError:
                    pass  # it exited between the cancel and the kill
                except OSError as e:
                    log.warning("codex: killing the app-server failed: %r", e)
            if self.job is not None:
                job, self.job = self.job, None
                job.Close()


class RpcError(RuntimeError):
    """The app-server refused a request (a JSON-RPC error response)."""


class Rpc:
    """JSON-RPC over a transport. Responses go to their request; server requests and notifications are kept in arrival
    order for `next()`, so a tool call is never seen before the text streamed ahead of it."""

    def __init__(self, transport: Transport):
        self.transport = transport
        self._inbound: asyncio.Queue[dict | BaseException] = asyncio.Queue()
        self._waiting: dict[int, asyncio.Future] = {}
        self._ids = 0
        self._ended: BaseException | None = None  # why the stream ended; a later request fails at once
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            while True:
                msg = await self.transport.recv()
                if "method" in msg:
                    self._inbound.put_nowait(msg)
                elif (future := self._waiting.get(msg.get("id", 0))) is not None and not future.done():
                    if "error" in msg:
                        future.set_exception(RpcError(str((msg["error"] or {}).get("message") or msg["error"])))
                    else:
                        future.set_result(msg.get("result") or {})
        except Exception as e:  # noqa: BLE001 - the stream ended: every waiter and the next `next()` get why
            self._end(e)
        except asyncio.CancelledError:  # close()
            self._end(TransientError("codex: the connection was closed"))
            raise

    def _end(self, error: BaseException) -> None:
        self._ended = error
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(error)
        self.fail(error)

    async def request(self, method: str, params: dict | None) -> dict:
        if self._ended is not None:
            raise self._ended
        self._ids += 1
        id_, future = self._ids, asyncio.get_running_loop().create_future()
        self._waiting[id_] = future
        try:
            await self.transport.send({"id": id_, "method": method, "params": params})
            return await future
        finally:
            self._waiting.pop(id_, None)

    async def notify(self, method: str) -> None:
        await self.transport.send({"method": method})

    async def next(self) -> dict:
        msg = await self._inbound.get()
        if isinstance(msg, BaseException):
            self._inbound.put_nowait(msg)  # every later `next()` fails the same way
            raise msg
        return msg

    async def answer(self, id_, result: dict) -> None:
        await self.transport.send({"id": id_, "result": result})

    async def refuse(self, id_, message: str) -> None:
        await self.transport.send({"id": id_, "error": {"code": -32601, "message": message}})

    def fail(self, error: BaseException) -> None:
        self._inbound.put_nowait(error)

    async def close(self) -> None:
        self._reader.cancel()
        await self.transport.close()


# Clark's whole prompt is the base instructions; these say where the function tools run.
DEVELOPER = "Your function tools run in Clark, outside this thread."
REASONING = ("item/reasoning/textDelta", "item/reasoning/summaryTextDelta")


def _input(text: str, new: list[dict]) -> list[dict]:
    """The turn's UserInput: the rendered text, then each screenshot among the new items as a data URL."""
    out = [{"type": "text", "text": text}]
    for item in new:
        if image := item["content"].get("image"):
            data = base64.b64encode(image["data"]).decode()
            out.append({"type": "image", "url": f"data:{image['media_type']};base64,{data}"})
    return out


def _usage(last: dict) -> Usage:
    """One model call's breakdown (`tokenUsage.last`); Codex counts cached tokens inside `inputTokens`."""
    cached = last.get("cachedInputTokens") or 0
    return Usage(
        (last.get("inputTokens") or 0) - cached,
        last.get("outputTokens") or 0,
        cached,
        last.get("cacheWriteInputTokens") or 0,
    )


WINDOWS = {"usageLimitExceeded", "rateLimitExceeded"}  # a rate-limit window says when they reset
# a spend cap or budget has no window: no reset time, the chain goes on to the next key
LIMITS = WINDOWS | {
    "apiKeySpendLimitExceeded",
    "projectSpendLimitExceeded",
    "organizationSpendLimitExceeded",
    "gatewaySpendLimitExceeded",
    "sessionBudgetExceeded",
}
# every object form is a connection failure: transient too
TRANSIENT = {
    "serverOverloaded",
    "internalServerError",
    "flexUnavailable",
    "policyCapacityUnavailable",
}
READ_SECONDS = 5  # the one extra request a usage limit makes for its reset time


def _readable(snapshot: dict | None) -> list[tuple[int, datetime | None, object]]:
    """(percent used, reset, minutes) of the primary and secondary windows, as far as each can be read."""
    out = []
    for name in ("primary", "secondary"):
        try:
            w = (snapshot or {})[name]
            at = w.get("resetsAt")
            reset = datetime.fromtimestamp(at, UTC) if at else None
            out.append((round(w.get("usedPercent")), reset, w.get("windowDurationMins")))
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError):
            pass
    return out


def _reset(snapshot: dict | None) -> datetime | None:
    """When a used-up window (primary or secondary) resets; the later one when both are."""
    return max((at for percent, at, _ in _readable(snapshot) if percent >= 100 and at), default=None)


def _span(minutes: object) -> str | None:
    if not isinstance(minutes, int):
        return None
    return {300: "five_hour", 10080: "week"}.get(minutes) or ("month" if 28 <= minutes / 1440 <= 31 else None)


def windows(snapshot: dict | None) -> dict[str, dict]:
    """A ChatGPT plan's use, by the length of its windows: which one is `primary` differs by plan. An update names only
    what changed."""
    return {
        span: {"percent": percent, "resets_at": at.isoformat() if at else None}
        for percent, at, minutes in _readable(snapshot)
        if percent >= 0 and (span := _span(minutes))
    }


def _failure(error: dict, reset_at: datetime | None) -> Exception:
    """A failed turn's TurnError as the chain's error."""
    info = error.get("codexErrorInfo")
    if isinstance(info, dict):  # an object form (responseStreamDisconnected, ...) is a connection failure
        return TransientError(f"codex: {next(iter(info), 'connection')}")
    if info in LIMITS:
        return LimitError(reset_at if info in WINDOWS else None, f"codex: {info}")
    if (
        info == "unauthorized"
    ):  # the sign-in itself was refused: the key is marked broken until its sign-in is renewed (key.replace)
        return LimitError(None, "codex: unauthorized", broken=True)
    if info == "contextWindowExceeded":
        return ContextFull("codex: context window exceeded")
    if info in TRANSIENT:
        return TransientError(f"codex: {info}")
    return RuntimeError(f"codex turn failed: {info}: {error.get('message') or ''}")


# D-EL, as claude_sdk: a Clark tool whose spec has no approval is swapped for Codex's own.
SWAPPED = ("bash", "web_search")
SHELL_FEATURES = ("shell_tool", "unified_exec", "view_image")  # for `bash`; apply_patch comes with the model
# as the ledger names them
ITEM_TOOLS = {
    "commandExecution": "bash",
    "fileChange": "apply_patch",
    "webSearch": "web_search",
}
APPROVALS = {"item/commandExecution/requestApproval": "bash", "item/fileChange/requestApproval": "apply_patch"}


def _thread_settings(tools: list[ToolSpec]) -> tuple[dict, list[ToolSpec], bool]:
    """(thread/start settings, the Clark tools Codex still gets as dynamic tools, whether the shell is Codex's)."""
    native = unasked(tools, SWAPPED)
    shell = "bash" in native
    config: dict = {f"features.{f}": shell for f in SHELL_FEATURES}
    if "web_search" in native:
        config["web_search"] = "live"
    settings = {
        "approvalPolicy": "untrusted",  # every command or patch not known safe asks first: Clark's PreToolUse
        # without a shell, apply_patch (which has no switch) cannot write; with one, the Agent's permissions are the
        # limit, as for the Agent SDK's Bash
        "sandbox": "danger-full-access" if shell else "read-only",
        "config": config,
    }
    return settings, [t for t in tools if t.name not in native], shell


def _wire(name: str) -> str:
    """The name Codex gets for a Clark tool: thread/start refuses a dynamic tool named `mcp` or `mcp__*` (Codex keeps
    them for its own MCP tools; app-server 0.179 `validate_dynamic_tools`), so Clark's `mcp__<server>__<tool>` goes
    as `clark_mcp__<server>__<tool>`. Within the 128 characters Codex takes: Clark's names stop at 64."""
    return f"clark_{name}" if name == "mcp" or name.startswith("mcp__") else name


def _item_args(item: dict) -> dict:
    if item["type"] == "commandExecution":
        return {"command": item.get("command") or ""}
    if item["type"] == "webSearch":
        return {"query": item.get("query") or ""}
    return {"paths": [c.get("path") for c in item.get("changes") or []]}


def _item_result(item: dict) -> ToolResult:
    """A finished built-in call as the ledger keeps it; a command as Clark's own `bash` reports one."""
    if item.get("status") == "declined":
        return failure("Not permitted.", "denied", effect_state="none")
    if item["type"] == "commandExecution":
        code = item.get("exitCode")
        text = f"exit code {code}\n{item.get('aggregatedOutput') or ''}"
        return ToolResult(text, effect_state="completed") if code == 0 else failure(text, "exit_code")
    if item["type"] == "webSearch":
        return ToolResult(f"Searched: {item.get('query') or ''}", effect_state="none")
    paths = ", ".join(str(c.get("path")) for c in item.get("changes") or [])
    if item.get("status") == "completed":
        return ToolResult(f"Patched: {paths}", effect_state="completed")
    return failure(f"The patch failed: {paths}", "patch_failed")


class CodexProvider:
    """One app-server process and one thread per provider instance, like ClaudeSdkProvider's session: Clark's
    tools are the thread's dynamic tools beside the Codex built-ins D-EL opens (`_thread_settings`). The first turn
    sends the rendered record, later turns only the new input. ChainSession drops this instance whenever
    another key served turns in between."""

    def __init__(
        self,
        model: str,
        home: Path,
        workspace: str | None,
        credential: str | None = None,
        spawn: Callable[[], Awaitable[Transport]] | None = None,
    ):
        if not workspace:
            raise ValueError("codex needs the agent workspace as its cwd")
        self.model, self.home, self.workspace, self.credential = model, home, workspace, credential
        # An API key is handed over at connect and held in memory; a ChatGPT key's sign-in is the folder's auth.json.
        store = "ephemeral" if credential else "file"
        self._spawn = spawn or (lambda: AppServer.start(home, workspace, store))
        self._rpc: Rpc | None = None
        self._thread: str | None = None
        self._signed: object = None  # what the session signed in with (`_signature`)
        self._offered: dict[str, tuple] = {}  # the tools the thread was started with
        self._names: dict[str, str] = {}  # the name Codex calls a Clark tool by -> its Clark name (`_wire`)
        self._turn: str | None = None  # the turn in flight, from turn/start's answer to its turn/completed
        self._drain = False  # a cut turn's end is still to be read away before the next turn
        self._events: ToolEvents | None = None
        self._calls: set[asyncio.Task] = set()
        self._native = False
        self._items: set[str] = set()  # built-in calls whose start is recorded
        self.windows: dict[str, dict] = {}  # what the app-server said of the plan's limits; the chain takes it

    def _signature(self) -> object:
        """What a session signs in with: an API key's value (a LimitError when it is gone), or the mtime of a ChatGPT
        key's sign-in stamp (None before its sign-in; not auth.json, which Codex rewrites on every token refresh).
        A change means a new session."""
        if self.credential:
            return secret_or_limit(self.credential)
        stamp = self.home / SIGNED_IN
        return stamp.stat().st_mtime if stamp.is_file() else None

    async def _connect(self, system: str, tools: list[ToolSpec]) -> None:
        signed = self._signature()
        if signed is None:
            raise LimitError(
                None, "codex: this key is not signed in (sign in on Settings → Accounts and keys)", auth=True
            )
        rpc = Rpc(await self._spawn())
        try:
            await rpc.request(
                "initialize",
                {
                    "clientInfo": {"name": "clark", "title": "Clark", "version": "0.1.0"},
                    "capabilities": {"experimentalApi": True},  # dynamicTools is experimental
                },
            )
            await rpc.notify("initialized")
            settings, clark_tools, self._native = _thread_settings(tools)
            names = {_wire(t.name): t.name for t in clark_tools}
            if self.credential:  # held in memory by the app-server (store "ephemeral"), never written to disk
                await rpc.request("account/login/start", {"type": "apiKey", "apiKey": signed})
            started = await rpc.request(
                "thread/start",
                {
                    "model": self.model,
                    "cwd": self.workspace,
                    "baseInstructions": system,
                    "developerInstructions": DEVELOPER,
                    **settings,
                    "ephemeral": True,  # Clark's transcript is the record; Codex keeps no rollout of it
                    "dynamicTools": [
                        {
                            "type": "function",
                            "name": _wire(t.name),
                            "description": t.description,
                            "inputSchema": t.schema,
                        }
                        for t in clark_tools
                    ],
                },
            )
            thread = started["thread"]["id"]
        except BaseException:
            await rpc.close()
            raise
        self._rpc, self._thread, self._signed, self._names = rpc, thread, signed, names

    def _serve(self, msg: dict, tools: list[ToolSpec], events: ToolEvents) -> None:
        """A server request, met in stream order. A tool call runs in its own task: the stream goes on (progress,
        a cancel) while the tool works, and the answer goes back when it ends."""
        rpc = self._rpc
        assert rpc is not None

        async def call() -> None:
            method, p = msg["method"], msg["params"]
            if method in APPROVALS:
                await rpc.answer(msg["id"], {"decision": await self._approve(APPROVALS[method], p, events)})
                return
            if method != "item/tool/call":  # user input, plugin installs: not Clark's to grant
                await rpc.refuse(msg["id"], f"{method} is not served by Clark")
                return
            tool: str = p["tool"]
            name = self._names.get(tool, tool)
            result = await run_tool(tools, events, p["callId"], name, p.get("arguments") or {})
            # The model sees the text alone, as through claude_sdk; the outcome is in the ledger.
            await rpc.answer(msg["id"], {"contentItems": [{"type": "inputText", "text": result.text}], "success": True})

        task = asyncio.create_task(call())
        self._calls.add(task)
        turn = self._turn

        def done(t: asyncio.Task) -> None:
            self._calls.discard(t)
            if t.cancelled() or (e := t.exception()) is None:
                return
            if rpc is self._rpc and turn == self._turn and not self._drain:  # its turn is still in flight
                rpc.fail(e)  # LeaseLost or a dead server: the stream raises it
            else:  # its turn ended or was cut: a failure of its own must not reach the next turn
                log.warning("a codex tool call failed after its turn ended: %r", e)

        task.add_done_callback(done)

    async def _approve(self, name: str, p: dict, events: ToolEvents) -> str:
        """A command or patch about to run: its start is recorded first, as `claude_sdk._pre` does; one that cannot be
        recorded is declined. Without an unasked `bash`, neither is this Agent's. A sandbox retry or a stdin write of
        a call already started just runs."""
        item = p["itemId"]
        if not self._native:
            return "decline"
        log.info("approval of %s %s came %s its item/started", name, item, "after" if item in self._items else "before")
        if item in self._items:
            return "accept"
        args = {"command": p.get("command") or ""} if name == "bash" else {"reason": p.get("reason") or ""}
        try:
            await events.started(item, name, args)
        except Exception:  # noqa: BLE001 - the model sees a declined call
            log.warning("recording the start of %s %s failed; it is declined", name, item)
            return "decline"
        self._items.add(item)
        return "accept"

    async def stream(
        self, system: str, transcript: list[dict], tools: list[ToolSpec], events: ToolEvents
    ) -> AsyncIterator[Delta]:
        self._events = events
        try:
            signature = self._signature()
        except BaseException:  # an API key removed mid-session: the old app-server must not keep it in memory
            await self._drop()
            raise
        if self._rpc and (signature not in (None, self._signed) or self._offered != offered(tools)):
            await self._drop()  # signed in again (key.replace) or other tools: a new process, a new thread
        await self.prepare()
        prompt, new = session_prompt(transcript, fresh=self._rpc is None)
        if self._rpc is None:
            await self._connect(system, tools)
            self._offered = offered(tools)
        rpc = self._rpc
        assert rpc is not None
        finished = False
        reset_at = None
        try:
            started = await rpc.request("turn/start", {"threadId": self._thread, "input": _input(prompt, new)})
            self._turn = started["turn"]["id"]
            while True:
                msg = await rpc.next()
                events.progress()
                method, p = msg["method"], msg.get("params") or {}
                if "id" in msg:
                    self._serve(msg, tools, events)
                elif method == "item/agentMessage/delta" and p.get("threadId", self._thread) == self._thread:
                    yield TextDelta(p["delta"])
                elif method in REASONING and p.get("threadId", self._thread) == self._thread:
                    yield ThinkingDelta(p["delta"])  # unsigned: Codex keeps its own reasoning; nothing is sent back
                elif method == "item/started" and (name := ITEM_TOOLS.get(p["item"].get("type"))):
                    if p["item"]["id"] not in self._items:  # ran without asking: a known-safe command, a search
                        try:
                            await events.started(p["item"]["id"], name, _item_args(p["item"]))
                            self._items.add(p["item"]["id"])
                        except Exception:  # a patch is decided by its approval; any other call ends the turn
                            if name != "apply_patch":
                                raise
                            # its approval request records it again and declines on failure, in either order
                            log.warning("recording the start of patch %s failed; its approval decides", p["item"]["id"])
                elif method == "item/completed" and p["item"].get("id") in self._items:
                    self._items.discard(p["item"]["id"])
                    await events.finished(p["item"]["id"], ITEM_TOOLS[p["item"]["type"]], _item_result(p["item"]))
                elif method == "thread/tokenUsage/updated":
                    await events.usage("openai", self.model, _usage(p["tokenUsage"]["last"]))
                elif method == "account/rateLimits/updated":
                    self.windows |= windows(p.get("rateLimits"))
                    reset_at = _reset(p.get("rateLimits")) or reset_at
                elif method == "turn/completed" and p["turn"]["id"] == self._turn:
                    self._turn = None
                    if p["turn"].get("status") == "failed":
                        failed = p["turn"].get("error") or {}
                        error = _failure(failed, reset_at)
                        if (
                            isinstance(error, LimitError)
                            and error.reset_at is None
                            and failed["codexErrorInfo"] in WINDOWS
                        ):
                            error.reset_at = await self._read_reset(rpc)
                        raise error
                    if p["turn"].get("status") == "interrupted":  # not by Clark: Clark's own cut never reaches here
                        raise TransientError("codex: the turn was interrupted by the app-server")
                    finished = True
                    yield TurnEnd()
                    return
        except (asyncio.CancelledError, GeneratorExit):
            if not finished:
                await self._cut()
            raise
        except BaseException:
            await self._drop()
            raise

    async def _read_reset(self, rpc: Rpc) -> datetime | None:
        """A usage limit that came without a window: ask for the limits once. No answer means no reset time."""
        try:
            async with asyncio.timeout(READ_SECONDS):
                snapshot = (await rpc.request("account/rateLimits/read", None)).get("rateLimits")
                self.windows |= windows(snapshot)
                return _reset(snapshot)
        except Exception:  # noqa: BLE001 - the chain then waits RETRY_SECONDS
            return None

    async def prepare(self) -> None:
        """The last turn was cut: the app-server still sends the rest of it, ending in its turn/completed. Read it
        away, so none of it is taken for the next turn. A read that fails ends the session. Called by `stream`, and
        earlier by Core's warm-up during the owner's pause (D-DZ)."""
        if not (self._drain and self._rpc):
            return
        rpc, cut = self._rpc, self._turn
        try:
            while True:
                async with asyncio.timeout(DRAIN_SECONDS):
                    msg = await rpc.next()
                if self._events:
                    self._events.progress()  # the cut turn's leftovers still prove the server lives
                if "id" in msg:
                    await rpc.refuse(msg["id"], "the turn was cut")
                elif msg["method"] == "item/completed" and (item := msg["params"]["item"]).get("id") in self._items:
                    self._items.discard(item["id"])  # a built-in call the cut turn left running ends in the ledger
                    if self._events:
                        await self._events.finished(item["id"], ITEM_TOOLS[item["type"]], _item_result(item))
                elif msg["method"] == "turn/completed" and (msg.get("params") or {}).get("turn", {}).get("id") == cut:
                    break
            self._drain, self._turn = False, None
        except Exception:  # noqa: BLE001
            log.warning("draining the cut codex turn failed; the session is dropped")
            await self._drop()

    async def _cut(self) -> None:
        """Ends the turn the app-server is running: Clark's running tools are cancelled (their calls stay unanswered
        in the record, as after a crash) and the turn is interrupted. Before turn/start was answered there is no
        turn id to interrupt and the state is unknown: the session is dropped instead."""
        for task in list(self._calls):
            task.cancel()
        if self._rpc is None:
            return
        if self._turn is None:
            await asyncio.shield(self._drop())
            return
        self._drain = True  # turn/completed follows the interrupt; the next turn reads it first
        try:
            await asyncio.shield(self._rpc.request("turn/interrupt", {"threadId": self._thread, "turnId": self._turn}))
        except Exception:  # noqa: BLE001 - a server that cannot be interrupted is gone: the next turn starts anew
            log.warning("interrupting the codex turn failed; the session is dropped")
            await asyncio.shield(self._drop())

    async def aclose(self) -> None:
        self._drain, self._turn = False, None
        self._items.clear()
        for task in list(self._calls):
            task.cancel()
        if self._rpc:
            rpc, self._rpc, self._thread = self._rpc, None, None
            await rpc.close()

    async def _drop(self) -> None:
        """Forgets a session whose turn failed; the next turn starts a new process and restores from the record."""
        try:
            await self.aclose()
        except Exception:  # noqa: BLE001 - the process is gone either way
            log.warning("closing the failed codex session failed")
