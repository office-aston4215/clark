"""Settings → Accounts and keys: the budgets of API keys, and what subscriptions used (D-FY). Prices and a ChatGPT
plan's use are read in the background. Claude's plan answers only with a model call, so its use comes with Clark's own
turns, and from here only when the owner asks."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from pydantic import AwareDatetime, Field

from clark.kernel import budget
from clark.kernel.db import Db
from clark.kernel.keys import Key, KeyStore, has_value, secret_name
from clark.kernel.secrets import secret
from clark.ui_api import catalog, models, ops

log = logging.getLogger(__name__)
PRICES = "https://models.dev/api.json"
PRICED = ("anthropic", "openai", "google")
PRICES_LAST = timedelta(days=1)
EVERY = 1800  # seconds between two rounds of `keep`
READ_SECONDS = 60
NAMES = {"anthropic": "Anthropic", "openai": "OpenAI"}
AWAY = {"five_hour": "5 hours", "week": "7 days", "month": "one month"}


async def _anthropic(key: Key, value: str) -> dict[str, dict]:
    """One very short turn: the limits come with its answer. `haiku` is Claude Code's own name for its cheapest
    model."""
    from claude_agent_sdk import RateLimitEvent

    from clark.providers import claude_sdk

    said: dict[str, dict] = {}
    async with catalog.claude_session(
        value, model="haiku", tools=[], max_turns=1, system_prompt="Answer: ok"
    ) as client:
        await client.query("ok")
        async for msg in client.receive_response():
            if isinstance(msg, RateLimitEvent):
                said |= claude_sdk.windows(msg.rate_limit_info.raw)
    return said


async def _openai(key: Key, value: str) -> dict[str, dict]:
    from clark.providers import codex

    async with catalog.codex_rpc(key, value) as rpc:
        return codex.windows((await rpc.request("account/rateLimits/read", None)).get("rateLimits"))


READERS: dict[str, Callable[[Key, str], Awaitable[dict[str, dict]]]] = {"anthropic": _anthropic, "openai": _openai}


async def _read(key: Key) -> dict[str, dict]:
    """What a subscription used; empty when the provider did not say. Its error is logged by name only."""
    try:
        value = await asyncio.to_thread(secret, secret_name(key.id)) or ""  # none for a ChatGPT key: Codex has it
        async with catalog.alone(key.id, READ_SECONDS):
            return await READERS[key.provider](key, value)
    except Exception as e:  # noqa: BLE001 - its text may hold the request
        if (task := asyncio.current_task()) and task.cancelling():  # closing the session failed in a cancelled read
            raise asyncio.CancelledError from None
        log.warning("reading the usage of a %s subscription failed (%s)", key.provider, type(e).__name__)
        return {}


async def fetch_prices() -> dict[str, dict]:
    """provider -> model id -> its price, as models.dev lists it."""
    async with httpx.AsyncClient(timeout=READ_SECONDS) as http:
        r = await http.get(PRICES)
    r.raise_for_status()
    listed = await asyncio.to_thread(r.json)
    return {p: {id_: m["cost"] for id_, m in listed[p]["models"].items() if m.get("cost")} for p in PRICED}


async def _prices(db: Db) -> None:
    rows = await db.select("model_prices")
    now = datetime.now(UTC)
    if rows and now - min(datetime.fromisoformat(r["read_at"]) for r in rows) < PRICES_LAST:
        return
    for provider, found in (await fetch_prices()).items():
        await db.upsert("model_prices", {"provider": provider, "models": found, "read_at": now.isoformat()})


async def tick(db: Db) -> None:
    """One round. Each part fails alone."""
    try:
        await _prices(db)
    except Exception as e:  # noqa: BLE001 - the last prices stay
        log.warning("reading the model prices failed (%s)", type(e).__name__)
    for key in await KeyStore(db).usable("openai"):
        if key.kind == "token" and await asyncio.to_thread(has_value, key) and (said := await _read(key)):
            await budget.read(db, key.id, said)


async def keep(db: Db) -> None:
    """For the life of ui-api."""
    while True:
        try:
            await tick(db)
        except Exception as e:  # noqa: BLE001 - tried again at the next round
            log.error("keeping the keys' usage failed (%s)", type(e).__name__)
        await asyncio.sleep(EVERY)


class Budget(ops.Args):
    amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)  # in the key's unit (`budget.UNITS`)
    refresh_at: AwareDatetime


class KeyBudget(models.KeyRef):
    """The key's budgets as they are to be: a span left out has none."""

    five_hour: Budget | None = None
    week: Budget | None = None
    month: Budget | None = None


@ops.op("key.budget", KeyBudget)
async def key_budget(db: Db, args: KeyBudget, caller: ops.Caller) -> dict:
    row = await models._row(db, args)
    if row["kind"] == "token":
        raise ops.OpError("refused", "A subscription's limits come from its provider; it takes no budget.")
    zone, now = ZoneInfo(await db.setting("schedules.default_timezone")), datetime.now(UTC)
    had = {b["span"]: datetime.fromisoformat(b["refresh_at"]) for b in await db.select("key_budgets", key_id=row["id"])}
    rows = []
    for span in budget.SPANS:
        if (want := getattr(args, span)) is None:
            continue
        at = want.refresh_at
        if not budget.refresh(span, at, -1, zone) <= now < at:
            raise ops.OpError("invalid", f"The next refresh must be in the future, at most {AWAY[span]} from now.")
        if span in had and budget.period(span, had[span], now, zone)[1] == at:
            at = had[span]  # as shown: a month that refreshes on the 31st keeps its day
        rows.append({"key_id": row["id"], "span": span, "amount": want.amount, "refresh_at": at.isoformat()})
    # Not one transaction, so what is kept is written first: a write that fails loses no budget, and saving again puts
    # it right.
    if rows:
        await db.upsert("key_budgets", rows)
    for span in had:
        if getattr(args, span) is None:
            await db.delete("key_budgets", key_id=row["id"], span=span)
    await models._audited(db, caller, "budget", row)
    return {}


@ops.op("key.usage", models.KeyRef)
async def key_usage(db: Db, args: models.KeyRef, caller: ops.Caller) -> dict:
    """Check now. On a Claude subscription it costs one very short message."""
    row = await models._row(db, args)
    if row["kind"] != "token":
        raise ops.OpError("refused", "Clark counts an API key's use itself; there is nothing to ask the provider.")
    key = Key(row["id"], row["provider"], row["kind"], row["label"])
    if not await asyncio.to_thread(has_value, key):
        raise ops.OpError(
            "refused",
            "This key is not signed in on the Main PC. Sign in again."
            if key.provider == "openai"
            else "This key has no value. Remove it and add it again.",
        )
    if not (said := await _read(key)):
        raise ops.OpError("failed", f"{NAMES[key.provider]} did not say what this subscription used.")
    if not await budget.read(db, key.id, said):
        raise ops.OpError("failed", "The usage was read but could not be saved. Try again.")
    return {}
