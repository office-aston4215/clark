"""An Agent's device tools: `device_list`, `device_task`, `recipe_rm`, given only to an
Agent with `permissions.devices`.

`device_look` is a quick read-only look: no session row, border, hold or input. It asks the device for the screen tree
and a screenshot over a controller socket (`Look`/`Looked`), then puts both and the question to one vision call on the
same model chain (`device_loop.look`). A device under a `device_task` already has a controller: device-link closes the
second socket 4409 and the look is `busy`. The screenshot lives in that call only, never stored.

`device_task` claims the device with a `device_sessions` row (a partial unique index keeps one open row per device),
opens the control link, sends `ControlStart`, and on `ControlReady(ok)` runs the fast loop (`device_loop.run`); it
then sends `ControlEnd`, closes the link, stores a named recipe and closes the row. It runs in its own asyncio task
(`ctx.device_run`): a cancelled turn leaves the device task running to its end, and its result then reaches the
transcript as a note (the executor finishes the call).

The Main Computer is the device in this PC's device app config (`device.json`): it is driven through `computer-use`
while that answers, else (test mode) through device-link's `/control/<id>` like every other device. Open rows of a
dead controller are closed `abandoned` by `abandon_own` at the Agent's start or by the supervisor's sweep."""

import asyncio
import contextlib
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from postgrest.exceptions import APIError
from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from clark.agent import device_loop
from clark.agent.codes import Codes
from clark.agent.device_loop import Outcome
from clark.agent.tools.schema import text_schema
from clark.common.config import control_headers
from clark.common.text import fenced, printable
from clark.device_link.control import BUSY, OFFLINE, REFUSED
from clark.kernel.audit import audit
from clark.kernel.live import watch
from clark.kernel.permissions import allowed_credentials, allowed_devices
from clark.kernel.proc import OncePerRun, core_error
from clark.kernel.rows import Row
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.kernel.voice_gate import connected, in_use
from clark.protocol import contracts
from clark.protocol.contracts import (
    BinaryFrame,
    ControlEnd,
    ControlEnded,
    ControlReady,
    ControlStart,
    Look,
    Looked,
)
from clark.protocol.device_endpoints import PORT as LINK_PORT
from clark.protocol.device_endpoints import TAKEBACK_IDLE_SECONDS
from clark.protocol.tree import render
from clark.providers.base import ChainExhausted, Unsupported

log = logging.getLogger(__name__)

UNIQUE_VIOLATION = "23505"
OWNER_IN_USE = "55000"  # raised by the `device_sessions` claim trigger while the owner's hold runs
HELD = "The owner took the device back; it is theirs until they stop using it: its screen goes off or locks, or 3 minutes pass without their input."
# the closing write of a session row is retried until it lands: after the first, doubling to the second
CLOSE_RETRY_SECONDS, CLOSE_RETRY_MAX_SECONDS = 1, 60
STOP_RETRY_MAX_SECONDS = 5  # the read that hears the owner's stop: soon after the database is back
NO_BORDER: dict[str, OncePerRun] = {}  # per device: one Core note per run of border failures
IDLE: dict[str, OncePerRun] = {}  # per device: one Core note per run of idle releases


class WsLink:
    """A control socket (`computer-use` or device-link's `/control`) as the loop's `Link`: screen frames (kind 3)
    kept by seq, every other message in order. A message that breaks the contract counts as the link closing."""

    def __init__(self, ws: ClientConnection):
        self.ws, self.frames, self.queue = ws, {}, deque()

    @property
    def code(self) -> int | None:
        return self.ws.close_code

    async def _next(self) -> None:
        raw = await self.ws.recv()
        try:
            if isinstance(raw, bytes):
                kind, seq, data = BinaryFrame.unpack(raw)
                if kind == BinaryFrame.SCREEN:
                    self.frames[seq] = bytes(data)
            else:
                self.queue.append(contracts.from_device.validate_json(raw))
        except (ValueError, ValidationError):
            await self.ws.close()
            raise ConnectionError("not a control message") from None

    async def send(self, msg) -> None:
        try:
            await self.ws.send(msg.model_dump_json())
        except ConnectionClosed:
            raise ConnectionError("the control link closed") from None

    async def receive(self):
        try:
            while not self.queue:
                await self._next()
        except (ConnectionClosed, ConnectionError):
            return None
        return self.queue.popleft()

    async def frame(self, seq: int) -> bytes:
        try:
            while seq not in self.frames:
                await self._next()
        except ConnectionClosed:
            raise ConnectionError("the control link closed") from None
        return self.frames.pop(seq)

    async def close(self) -> None:
        await self.ws.close()


async def _open_link(device: dict, main: bool) -> WsLink:
    # here: it loads comtypes (COM) and the screen code
    from clark.screen.control import CONTROL_PORT

    url = f"ws://127.0.0.1:{CONTROL_PORT}/control" if main else f"ws://127.0.0.1:{LINK_PORT}/control/{device['id']}"
    headers = control_headers()
    # no cap (D-Z); no compression: it stays on this PC, and deflating a screenshot (a JPEG) costs more than sending it
    return WsLink(await connect(url, additional_headers=headers, max_size=None, proxy=None, compression=None))


async def _is_main(device: dict) -> bool:
    """The device is this PC's own device app and `computer-use` answers."""
    # here: it imports the screen code (comtypes)
    from clark.device import link as device_app

    try:
        config = device_app.load_config()
    except (OSError, ValueError, KeyError):  # an unreadable device.json: this PC has no device app
        return False
    return bool(config) and config.get("device_id") == device["id"] and await device_app.computer_use_running()


async def abandon_own(db, agent_id: str) -> None:
    """At the Agent's start: its open rows belong to a run that died."""
    await db.update(
        "device_sessions", {"ended_at": "now", "outcome": "abandoned"}, is_null=("ended_at",), agent_id=agent_id
    )


def _out(kind: str, text: str | None = None) -> ToolResult:
    message = f"Outcome: {kind}." + (f"\n{text}" if text else "")
    if kind in ("ok", "done"):
        return ToolResult(message, effect_state="completed")
    return failure(message, kind, retryable=kind in ("offline", "in_use", "busy"))


def _yes(value) -> str:
    return "unknown" if value is None else ("yes" if value else "no")


def _using(device: dict, held: dict[str, str], now: datetime) -> str:
    """Who has the device, by the same judgments `device_task` refuses on: another Agent's open session, the owner's
    take-back hold (`owner_until`, which refuses `owner_in_use`) and the owner's own use right now. A list that leaves
    the hold out sends the Agent in to be refused, again and again (2026-12-26 22:05, five retries)."""
    if device["id"] in held:
        return f"by {held[device['id']]}"
    until = device.get("owner_until")
    if until and datetime.fromisoformat(until) > now:
        return f"by the owner, taken back until {until}"
    return "by the owner" if in_use(device, now) else "no"


def _args(raw) -> dict:
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"args is not valid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise TypeError("args must be a JSON object.")
    return raw


# How an Agent finishes a two-step sign-in, whichever screen it is on (D-GE)
SIGN_IN = (
    "Two-step sign-ins: Clark types authenticator codes, stored second passwords and codes sent by mail or message by "
    "itself; name the credential in the goal, never a code. When the result says the page waits for an approval in a phone "
    "app, start a device_task on the phone at once and give it the service, that Clark just started this sign-in and any "
    "number shown; then go back to the page. Approve nothing Clark did not start: tell the owner. A PIN keypad (number "
    "keys of the app's own and no text field) is Clark's to press too, one key per digit, scrambled or not. Ask the owner "
    "only when every method left needs them (a fingerprint, a passkey, a CAPTCHA)."
)


def capable(device: Row, capability: str) -> bool:
    """Only capabilities explicitly advertised by the supported device protocol are available."""
    return capability in (device.get("capabilities") or [])


async def until_done(what: str, call: Callable[[], Awaitable[Any]], longest: float = CLOSE_RETRY_MAX_SECONDS) -> Any:
    """The call's answer, retried until it lands (no cap, D-Z): the wait doubles up to `longest` seconds. A run of the
    same error is logged once, with its traceback, and once more when the call lands."""
    delay, failed, problem = CLOSE_RETRY_SECONDS, 0, None
    while True:
        try:
            answer = await call()
        except Exception as e:
            failed += 1
            if repr(e) != problem:
                problem = repr(e)
                log.exception("%s failed; retrying until it lands", what)
            await asyncio.sleep(delay)
            delay = min(delay * 2, longest)
        else:
            if failed:
                log.info("%s landed after %s failed tries", what, failed)
            return answer


def windows(looked: Looked, platform: str | None) -> str:
    """The foreground app and, on Windows, the window list. A phone or watch reads one app's screen and has no
    windows."""
    head = [f"Foreground app: {looked.app or 'unknown'}"]
    if platform == "windows":
        roots = [n for n in looked.nodes if n.role == "window"]
        head += [
            "Windows:",
            *(
                [f"- [{n.i}] {n.name!r}" + (f" on monitor {n.monitor}" if n.monitor is not None else "") for n in roots]
                or ["none read"]
            ),
        ]
    # titles and the app name are screen text (a browser's title is the web page's): inside a fence
    return fenced("device windows", "\n".join(head))


async def ask_look(link, monitor: int | Literal["all"] | None) -> Looked | ToolResult:
    """The device's answer and its screenshot, or the outcome text when it could not be had."""
    try:
        await link.send(Look(seq=1, screenshot=True, monitor=monitor))
        while True:
            m = await link.receive()
            if m is None:
                code = getattr(link, "code", None)
                if code == REFUSED:
                    return _out("failed", "The control key was refused; setup makes it.")
                if code == BUSY:
                    return _out("busy", "The device is under another controller (a device_task is running).")
                if code is None or code == OFFLINE:
                    return _out("offline")
                return _out("failed", f"The control link closed unexpectedly (code {code}).")
            if isinstance(m, Looked) and m.seq == 1:
                return m
    except ConnectionError:
        return _out("offline")


class DeviceTools:
    """The handlers of one Agent's device tools. `ctx` (the executor's conversation) gives `db`, `model_chain`,
    `task_id()` and `device_run(coro, args)`."""

    def __init__(self, agent_row: dict, ctx, run_loop, open_link):
        self.agent, self.ctx, self.db, self.permitted = agent_row, ctx, ctx.db, allowed_devices(agent_row)
        self.run_loop, self.open_link = run_loop, open_link

    async def find(self, arg: str) -> dict | ToolResult:
        """The permitted device with this id or exact name, or the refusal."""
        found = [r for r in await self.db.select("devices", in_={"id": self.permitted}) if arg in (r["id"], r["name"])]
        if len(found) != 1:
            return _out("denied", "That is not one of your permitted devices; device_list shows them.")
        return found[0]

    async def controllable(self, arg: str) -> dict | ToolResult:
        device = await self.find(arg)
        if isinstance(device, dict) and not capable(device, "control"):
            return _out("control_off", "This device cannot be controlled.")
        if isinstance(device, dict) and device["platform"] == "wear" and not device.get("worn"):
            return _out("not_worn", "The watch is not on the owner's wrist.")
        return device

    async def reach(self, device: dict) -> bool | ToolResult:
        """Whether the device is driven as the Main Computer (`_is_main`), or why it cannot be reached now."""
        (state,) = await self.db.select("system_state", id=1)
        if state["emergency_stop"]:
            return _out("stopped", "The emergency stop is on.")
        main = await _is_main(device)
        if not (main or connected(device)):
            return _out("offline", "The device is not connected.")
        return main

    async def holders(self) -> dict[str, str]:
        """Device id -> the slug of the Agent holding it."""
        slugs = {a["id"]: a["slug"] for a in await self.db.select("agents")}
        rows = await self.db.select("device_sessions", is_null=("ended_at",), in_={"device_id": self.permitted})
        return {r["device_id"]: printable(slugs.get(r["agent_id"], "a removed agent"), newlines=False) for r in rows}

    async def credentials(self) -> list[dict]:
        return await self.db.select("credentials", order="name", in_={"name": allowed_credentials(self.agent)})

    async def device_list(self, _: dict) -> ToolResult:
        rows, held = await self.db.select("devices", order="name", in_={"id": self.permitted}), await self.holders()
        now = datetime.now(UTC)
        lines = ["Devices:"]
        for r in rows:
            online = connected(r) or await _is_main(r)
            lines.append(
                f"- {r['id']} {printable(r['name'], newlines=False)!r}: {r['platform']}, connected {_yes(online)}, "
                f"in use {_using(r, held, now)}, locked {_yes(r.get('locked'))}, "
                f"control {_yes(r.get('control'))}, unlock {r.get('unlock')}"
            )
        recipes = []
        for platform in sorted({r["platform"] for r in rows}):
            for rec in await self.db.select("device_recipes", order="name", platform=platform):
                recipes.append(
                    f"{platform}: {rec['name']} (app {rec['app']}; params: {', '.join(rec['params']) or 'none'})"
                )
        lines.append("Recipes:")
        lines.append(fenced("device recipes", "\n".join(recipes)) if recipes else "none")
        lines.append("Credentials you may use (names only; Clark types the values):")
        lines += [
            f"- {c['name']}: parts {', '.join(c['parts'])}; apps {', '.join(c['apps']) or 'none'}; "
            f"sites {', '.join(c['sites']) or 'none'}"
            for c in await self.credentials()
        ] or ["none"]
        return ToolResult("\n".join(lines), effect_state="none")

    async def owner_stopped(self, session_id: str) -> None:
        """Returns once the owner stopped this session (`device_sessions.stop_at`), or its row ended or went with its
        device: nobody could stop it any more. No filter: Realtime never sends a deleted row to a filtered watch, and
        one for each session would rebuild the process's channel."""
        async for _ in watch(self.db, "device_sessions", None):
            # a failed read is tried again soon: a stop must not wait for the next wake
            rows = await until_done(
                f"reading device session {session_id}",
                lambda: self.db.select("device_sessions", id=session_id),
                STOP_RETRY_MAX_SECONDS,
            )
            if not rows or rows[0].get("stop_at") or rows[0].get("ended_at"):
                return

    async def _work(
        self, link, meter, session: dict, device: dict, goal: str, recipe: dict | None, args: dict
    ) -> Outcome:
        """The session over an open link: the device's answer to ControlStart, then the fast loop to its end."""
        await link.send(ControlStart(session=session["id"], unlock=True, purpose=printable(goal, newlines=False)[:200]))
        first = await link.receive()
        if isinstance(first, ControlReady) and first.outcome == "ok":
            NO_BORDER.setdefault(device["id"], OncePerRun()).ok()  # a session that showed its border ends the run
            # never a stored credential on the wrist
            allowed = (
                {}
                if device["platform"] == "wear"
                else {c["name"]: {"apps": c["apps"], "sites": c["sites"]} for c in await self.credentials()}
            )
            outcome = await self.run_loop(
                link,
                self.ctx.model_chain,
                goal,
                recipe,
                args,
                allowed,
                device["platform"],
                self.db,
                session=str(session["id"]),
                events=meter,
                codes=Codes(self.db, self.agent),
            )
            idle = IDLE.setdefault(device["id"], OncePerRun())
            if outcome.kind == "idle":
                await idle.failed(
                    lambda: core_error(
                        self.db,
                        f"Device {device['id']}: the device task was released after "
                        f"{device_loop.DEVICE_IDLE_SECONDS} s without an action.",
                    )
                )
            else:
                idle.ok()
        elif isinstance(first, ControlReady) and first.outcome == "no_border":
            outcome = Outcome("failed", "The device could not show its control border.")
            await NO_BORDER.setdefault(device["id"], OncePerRun()).failed(
                lambda: core_error(
                    self.db,
                    f"Device {device['id']}: a device task failed because the control border could not be shown.",
                )
            )
        elif isinstance(first, ControlReady):
            outcome = Outcome(device_loop.READY[first.outcome])
        elif isinstance(first, ControlEnded):
            outcome = Outcome(device_loop.ENDED[first.reason])
        elif (code := getattr(link, "code", None)) == REFUSED:  # closed before it was ready
            outcome = Outcome("failed", "The control key was refused; setup makes it.")
        else:  # another controller holds it, or the device is gone
            outcome = (
                Outcome("in_use", "Another controller has the device (a task, or a quick look that holds it briefly).")
                if code == BUSY
                else Outcome("offline")
            )
        return outcome

    async def control(
        self, session: dict, device: dict, main: bool, goal: str, recipe: dict | None, args: dict
    ) -> Outcome:
        try:
            link = await self.open_link(device, main)
        except (OSError, InvalidHandshake, TimeoutError):
            return Outcome("offline", "The control link did not open.")

        working = asyncio.ensure_future(self._work(link, self.ctx.meter(), session, device, goal, recipe, args))
        stop = asyncio.ensure_future(self.owner_stopped(session["id"]))
        try:
            await asyncio.wait({working, stop}, return_when=asyncio.FIRST_COMPLETED)
            if working.done():
                outcome = working.result()
            else:
                stop.result()  # a watch that broke fails the session: it could no longer be stopped
                working.cancel()
                (ended,) = await asyncio.gather(working, return_exceptions=True)
                # one that ended in the same moment keeps its own outcome: a take-back must still hold the device
                outcome = (
                    ended
                    if isinstance(ended, Outcome)
                    else Outcome("stopped", "The owner stopped this device session.")
                )
            with contextlib.suppress(ConnectionError):
                await link.send(ControlEnd(session=session["id"], reason=outcome.kind))
            return outcome
        except ConnectionError:
            return Outcome("offline")
        finally:
            working.cancel()
            stop.cancel()
            await asyncio.gather(working, stop, return_exceptions=True)
            await link.close()

    async def close_row(self, session_id: str, ended: dict) -> None:
        """Until it lands: an open row holds the device for as long as this Agent beats."""
        await until_done(
            f"closing device session {session_id}",
            lambda: self.db.update("device_sessions", ended, is_null=("ended_at",), id=session_id),
        )

    async def hold_device(self, device_id: str) -> None:
        """The owner's take-back hold, whatever the device reported: the side key's own screen-off may be known
        first."""
        held = await until_done(
            f"holding device {device_id} for the owner",
            lambda: self.db.rpc("device_hold", p_device=device_id, p_seconds=TAKEBACK_IDLE_SECONDS),
        )
        if held:
            await audit(self.db, "device.hold", device_id, {"seconds": TAKEBACK_IDLE_SECONDS})

    async def drive(self, device: dict, task_id: str, goal: str, recipe_name: str | None, args: dict) -> ToolResult:
        main = await self.reach(device)
        if isinstance(main, ToolResult):
            return main
        if (until := device.get("owner_until")) and datetime.fromisoformat(until) > datetime.now(UTC):
            return _out("owner_in_use", HELD)
        recipe = None
        if recipe_name:
            found = await self.db.select("device_recipes", platform=device["platform"], name=recipe_name)
            if not found:
                return failure(
                    f"There is no recipe {recipe_name!r} for {device['platform']}; device_list shows them.",
                    "not_found",
                    effect_state="none",
                )
            recipe = found[0]
            await self.db.update("device_recipes", {"used_at": "now"}, id=recipe["id"])
        row = {
            "device_id": device["id"],
            "agent_id": self.agent["id"],
            "task_id": task_id,
            "goal": goal,
            "recipe": recipe_name,
        }
        try:
            session = await self.db.insert("device_sessions", row)
        except APIError as e:
            if e.code == OWNER_IN_USE:  # the claim's own trigger: the hold appeared after `device` was read
                return _out("owner_in_use", HELD)
            if e.code != UNIQUE_VIOLATION:
                raise
            holder = (await self.holders()).get(device["id"], "another task")
            return _out(
                "in_use", f"The device is in use by {holder}; a quick look may also be holding it for a moment."
            )
        outcome = Outcome("abandoned")  # cancelled: the process is going down
        try:
            outcome = await self.control(session, device, main, goal, recipe, args)
        except Exception:
            log.exception("device task on %s failed", device["id"])
            outcome = Outcome("failed", "The device task failed with an error; details are in the agent's log.")
        finally:
            ended = {
                "ended_at": "now",
                "outcome": outcome.kind,
                "result": outcome.result,
                "steps": outcome.steps,
                "recipe": outcome.recipe or recipe_name,
            }
            if outcome.kind == "taken_back":  # before the row closes, while the device is still claimed
                await self.hold_device(device["id"])
            await self.close_row(session["id"], ended)
        if outcome.saved:
            await self.db.upsert(
                "device_recipes", {"platform": device["platform"], **outcome.saved}, on_conflict="platform,name"
            )
        text = fenced("device result", outcome.result) if outcome.result else None
        if outcome.recipe:
            text = f"{text or ''}\nRecipe saved: {outcome.recipe}."
        return _out(outcome.kind, text)

    async def device_task(self, a: dict) -> ToolResult:
        task_id = self.ctx.task_id()  # now: Core's current work can change across the awaits below
        try:
            args = _args(a.get("args"))
        except (ValueError, TypeError) as e:
            return failure(str(e), "invalid_arguments", effect_state="none")
        device = await self.controllable(a["device"])
        if isinstance(device, ToolResult):
            return device
        # Its own task: a cancelled turn (an owner interrupt, a voice cut-in) leaves the device task running.
        return await self.ctx.device_run(self.drive(device, task_id, a["goal"], a.get("recipe") or None, args), a)

    async def device_look(self, a: dict) -> ToolResult:
        monitor: int | Literal["all"] | None = None
        raw = a.get("monitor")
        if raw == "all":
            monitor = "all"
        elif raw is not None and raw != "":  # 0 is the primary monitor, not the default
            try:
                monitor = int(raw)
            except (ValueError, TypeError):  # a list or an object as well: a named refusal
                return failure('monitor must be a monitor number or "all".', "invalid_arguments", effect_state="none")
        device = await self.controllable(a["device"])
        if isinstance(device, ToolResult):
            return device
        main = await self.reach(device)
        if isinstance(main, ToolResult):
            return main
        await audit(self.db, "device.look", device["id"], {"agent": self.agent["slug"]})  # never the screen's content
        try:
            link = await self.open_link(device, main)
        except (OSError, InvalidHandshake, TimeoutError):
            return _out("offline", "The control link did not open.")
        try:
            looked = await ask_look(link, monitor)
            image = None
            if isinstance(looked, Looked) and looked.screenshot:
                image = await link.frame(1)
        except ConnectionError:
            return _out("offline")
        finally:
            await link.close()
        if isinstance(looked, ToolResult):
            return looked
        if looked.outcome != "ok":
            why = {
                "stopped": "The emergency stop is on.",
                "control_off": "The device's control service is off.",
                "busy": "The device is in a control session.",
                "failed": "The device could not read its screen.",
            }
            return _out(looked.outcome, printable(looked.note, newlines=False) if looked.note else why[looked.outcome])
        parts = [windows(looked, device.get("platform"))]
        if looked.note:
            parts.append(f"Note: {printable(looked.note, newlines=False)}")
        try:
            answer = await device_loop.look(
                self.ctx.model_chain, a.get("question") or None, looked, image, looked.note, self.ctx.meter()
            )
            return _out("ok", "\n".join([fenced("device look", answer), *parts]))
        except (ChainExhausted, Unsupported) as e:
            parts.append(f"No model could look at the screen image: {e}. The screen as text:")
            parts.append(fenced("device screen", render(looked.nodes) or "(nothing was read)"))
            return _out("ok", "\n".join(parts))

    async def recipe_rm(self, a: dict) -> ToolResult:
        device = await self.find(a["device"])
        if isinstance(device, ToolResult):
            return device
        gone = await self.db.delete("device_recipes", platform=device["platform"], name=a["name"])
        if gone:
            return ToolResult(f"Recipe {a['name']!r} removed.", effect_state="completed")
        return failure(f"There is no recipe {a['name']!r} for {device['platform']}.", "not_found", effect_state="none")


def device_tools(agent_row: dict, ctx, run_loop=device_loop.run, open_link=_open_link) -> list[ToolSpec]:
    tools = DeviceTools(agent_row, ctx, run_loop, open_link)
    device = "The device's id (or its exact name) from device_list."
    return [
        ToolSpec(
            "device_list",
            "List the devices you may operate (connected, in use, locked, control ready), the stored recipes and "
            "the credentials you may use (names, parts, where they may be typed; never values).",
            text_schema({}),
            tools.device_list,
            effect=False,
        ),
        ToolSpec(
            "device_task",
            "Operate a device (its screen and apps) to reach a goal; returns the outcome (done, failed, taken_back, "
            "stopped, offline, locked, in_use, owner_in_use, idle, denied, model_failed, control_off, not_worn, "
            "busy: a call or an alarm is on the phone or watch, needs_input) and the result. "
            "Fails at once when the device is offline, locked, in use, or the emergency stop is on; wait with a "
            "device trigger if needed. A recipe replays stored steps first. " + SIGN_IN,
            text_schema(
                {"device": device, "goal": "What to do on the device."},
                {
                    "recipe": "A recipe name from device_list to replay.",
                    "args": "The recipe's parameters as a JSON object string.",
                },
            ),
            tools.device_task,
            effect=True,
        ),
        ToolSpec(
            "device_look",
            "A quick read-only look at a device's screen, right now: no session, no border, nothing is touched. A "
            "vision model looks at a screenshot of the screen and its elements and answers your question (or "
            "describes the screen); returns the answer and the window list. Use it to see what is showing; use "
            "device_task to do something. Refused when the device is offline, in a device_task (busy) or the "
            "emergency stop is on. A locked phone is read like any screen; a locked PC cannot be read and the "
            "result says so.",
            text_schema(
                {"device": device},
                {
                    "question": "What to find out from the screen; default: describe it.",
                    "monitor": "A monitor number or 'all' (Windows; default: the one with the focused window).",
                },
            ),
            tools.device_look,
            effect=False,
        ),
        ToolSpec(
            "recipe_rm",
            "Forget a stored recipe of the device's platform.",
            text_schema({"device": device, "name": "The recipe's name."}),
            tools.recipe_rm,
            effect=True,
        ),
    ]
