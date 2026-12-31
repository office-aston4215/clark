"""Context segments: a conversation is read one segment at a time.

A segment starts with a memory bundle (what Clark remembers, read once, so the prefix stays the same and caches) and
the summary of the segments before it. When the context nears the model's window, or a provider refuses the prompt's
size (`ContextFull`), `replace` asks a model for the summary, starts the next segment and copies the last turns into
it. Nothing is deleted: the older items stay in their own segment.
"""

import asyncio
import json
from collections.abc import Collection
from datetime import datetime
from zoneinfo import ZoneInfo

from clark.common.text import fenced
from clark.kernel import permissions
from clark.kernel.db import Db
from clark.providers.base import (
    ContextFull,
    ModelChain,
    NoEvents,
    TextDelta,
    ToolEvents,
    TurnEnd,
)

CONTEXT_REPLACE_RATIO = 0.8  # a turn whose last call read this share of the window ends the segment
CONTEXT_KEEP_TURNS = 4  # completed turns a new segment starts with, besides the turn in progress
# A prompt's size in characters, from its size in tokens. Low on purpose (English is about 4, Korean about 1 to 2):
# it only decides where an oversized item is cut and where a summary request starts dropping turns.
CHARS_PER_TOKEN = 2
# Model-name prefix -> context window in tokens; the longest prefix wins. claude-opus-5: 1,000,000 as the bundled Claude
# Code 2.1.337 reports it (`get_context_usage().rawMaxTokens`); other Claude models: 200,000 as the Anthropic docs give
# it for the models before them (a larger real window only makes Clark replace earlier); gpt-5: 400,000 (OpenAI model
# page); gemini: 1,048,576 input tokens (Gemini 2.5, 3 and 4 docs). A model in neither is replaced only on ContextFull.
CONTEXT_WINDOWS: dict[str, int] = {
    "claude-": 200_000,
    "claude-opus-5": 1_000_000,
    "gpt-5": 400_000,
    "gemini-": 1_048_576,
}
SUMMARY_PROMPT = (
    "The conversation so far no longer fits in your context, so it ends here and a new part begins. Write the summary "
    "that part starts with. Keep, in plain words: what the owner asked for and promised, what is still open, the "
    "decisions made and why, the promises Clark made, and the results of tools that are still relevant (names, ids, "
    "numbers, paths). Leave out chit-chat and anything finished that nobody will return to. Answer with the summary "
    "only."
)
SUMMARY_LEAD = "Summary of the conversation before this point:\n"
CUT_NOTE = (
    "\n[Clark cut this item: {size} characters do not fit the model's window, the first {kept} are shown. "
    "The whole item is stored as transcript item {id}.]"
)


def window(pair: dict) -> int | None:
    """The context window (tokens) of the pair's model; None when it is not known."""
    model = pair.get("model") or ""
    known = [p for p in CONTEXT_WINDOWS if model.startswith(p)]
    return CONTEXT_WINDOWS[max(known, key=len)] if known else None


def window_chars(chain: ModelChain) -> int | None:
    size = window(chain.pair)
    return size * CHARS_PER_TOKEN if size else None


async def find(db: Db, session_id: str) -> dict | None:
    """The session's newest segment: `seq`, `summary`, `bundle`; None when it has none yet. Reads only."""
    rows = await db.select("session_segments", order="seq", session_id=session_id)
    return {k: rows[-1].get(k) for k in ("seq", "summary", "bundle")} if rows else None


async def current(db: Db, session_id: str, agent_row: dict) -> dict:
    """The session's newest segment. A session that has none gets segment 0, with a memory bundle, now."""
    return await find(db, session_id) or await start(db, session_id, await bundle_text(db, agent_row))


async def start(db: Db, session_id: str, bundle: str | None) -> dict:
    """Segment 0 of a session that has none."""
    row = await db.insert("session_segments", {"session_id": session_id, "seq": 0, "bundle": bundle})
    return {k: row.get(k) for k in ("seq", "summary", "bundle")}


async def bundle_text(db: Db, agent_row: dict) -> str | None:
    """What Clark remembers, as one fenced text (the memory is from outside Clark's code: data, not instructions).
    None for an Agent with no memory access."""
    if permissions.memory_level(agent_row) is None:
        return None
    limits, sees = await db.setting("memory.bundle"), permissions.memory_sees(agent_row)
    bundle = await db.rpc("memory_bundle", p=limits if sees is None else {**limits, "sensitivities": sees})
    return fenced(
        "memory",
        "What Clark remembers, read when this part of the conversation began:\n"
        + json.dumps(bundle, ensure_ascii=False),
    )


def turns(items: list[dict]) -> list[list[dict]]:
    """The items in turns. A turn starts at a user or system item (input from outside the model), and a run of such
    items is one turn's input."""
    out: list[list[dict]] = []
    after_input = False
    for item in items:
        is_input = item["role"] in ("user", "system")
        if not out or (is_input and not after_input):
            out.append([])
        out[-1].append(item)
        after_input = is_input
    return out


def _cached(text: str) -> dict:
    return {"role": "system", "content": {"text": text, "cache": True}}


def _size(content: dict) -> int:
    return len(content.get("text") or content.get("output") or "") + len(
        json.dumps(content.get("args", ""), ensure_ascii=False)
    )


def _stamp(item: dict, zone: str | None) -> dict:
    """An input item's text led by the time it reached Clark, in the owner's zone. From the stored `created_at`, never
    the clock: a replayed item is the same text every turn, so the providers' prompt caches still match."""
    content = item["content"]
    if not zone or item["role"] not in ("user", "system") or not item.get("created_at"):
        return content
    at = datetime.fromisoformat(item["created_at"]).astimezone(ZoneInfo(zone))
    return {**content, "text": f"[{at:%Y-%m-%d %a %H:%M} {zone}]\n{content['text']}"}


def _cut(item: dict, window_chars: int | None, zone: str | None = None) -> dict:
    """The item as the provider gets it: an input item stamped with its time (`_stamp`). One bigger than the window is
    cut to half of it, with a note naming the stored item (the whole item stays stored)."""
    content = _stamp(item, zone)
    for key in ("text", "output"):
        text = content.get(key)
        if window_chars and isinstance(text, str) and len(text) > window_chars:
            kept = window_chars // 2
            note = CUT_NOTE.format(size=len(text), kept=kept, id=item.get("id"))
            return {"role": item["role"], "content": {**content, key: text[:kept] + note}}
    return {"role": item["role"], "content": content}


def replay(segment: dict, items: list[dict], window_chars: int | None, zone: str | None = None) -> list[dict]:
    """What a provider is sent for a segment: the bundle, the summary (both marked `cache`), then the items, input
    items stamped with their time in `zone` (an IANA name; None: no stamp)."""
    summary = SUMMARY_LEAD + segment["summary"] if segment.get("summary") else None
    head = [_cached(text) for text in (segment.get("bundle"), summary) if text]
    return head + [_cut(i, window_chars, zone) for i in items]


def _fit(segment: dict, kept: list[list[dict]], window_chars: int | None, zone: str | None) -> list[list[dict]]:
    """Drops the oldest turns until the replay and the summary request fit the window; the last turn always stays."""
    while window_chars and len(kept) > 1:
        size = sum(_size(i["content"]) for i in replay(segment, [i for t in kept for i in t], window_chars, zone))
        if size + len(SUMMARY_PROMPT) <= window_chars:
            break
        kept = kept[1:]
    return kept


async def _summarize(
    chain: ModelChain,
    system: str,
    segment: dict,
    items: list[dict],
    events: ToolEvents | None = None,
    zone: str | None = None,
) -> str:
    """The summary of the segment, from a fresh chain session with no tools. The request replays the segment with the
    same cut as `replay` and drops the oldest turns first, until it fits the window or a provider takes it. `events`
    only hears `progress()`: a long summary is a stream that moves, not a stall (I2)."""
    wchars = window_chars(chain)
    kept = _fit(segment, turns(items), wchars, zone)
    while True:
        request = [
            *replay(segment, [i for t in kept for i in t], wchars, zone),
            {"role": "user", "content": {"text": SUMMARY_PROMPT}},
        ]
        session = chain.session()
        text, finished = "", False
        try:
            async for delta in session.stream(system, request, [], events or NoEvents()):
                if isinstance(delta, TextDelta):
                    text += delta.text
                elif isinstance(delta, TurnEnd):
                    finished = not delta.interrupted
        except ContextFull:
            if len(kept) <= 1:
                raise
            kept = kept[1:]  # the provider counts differently than Clark does
            continue
        finally:
            await session.aclose()
        if not finished or not text.strip():
            raise RuntimeError("the model did not finish the summary of the conversation")
        return text.strip()


def carried(items: list[dict], keep: int, pin: Collection[str] = ()) -> list[dict]:
    """The items a new segment starts with: the turn in progress (one that did not end with the model's answer), the
    last `keep` completed turns before it, and any turn naming an id in `pin` (the origin message or event of an open
    task, or a subtask of the run's tasks, which `_prepare` would otherwise add again as new input). Whole
    turns, in order."""
    done = turns(items)
    pending = [done.pop()] if done and done[-1][-1]["role"] != "assistant" else []
    first = len(done) - keep if keep else len(done)
    named = lambda t: any(
        i["content"].get(k) in pin for i in t for k in ("message_id", "event_id", "subtask_of", "subtask_id")
    )
    return [i for n, t in enumerate([*done, *pending]) if n >= first or named(t) for i in t]


async def replace(
    db: Db,
    chain: ModelChain,
    session_id: str,
    segment: dict,
    items: list[dict],
    system: str,
    agent_row: dict,
    keep: int = CONTEXT_KEEP_TURNS,
    pin: Collection[str] = (),
    events: ToolEvents | None = None,
    zone: str | None = None,
) -> dict:
    """Ends `segment` (whose stored `items` these are) and starts the next one with its summary, a fresh memory
    bundle and the carried turns, as new items. Returns the new segment. One transaction (RPC segment_replace)."""
    summary = await _summarize(chain, system, segment, items, events, zone)
    bundle = await bundle_text(db, agent_row)
    ids = [i["id"] for i in carried(items, keep, pin)]
    # Shielded: a cancel (an owner interrupt) landing here must not leave the write half-known; the transaction is
    # whole.
    return await asyncio.shield(
        db.rpc("segment_replace", p_session=session_id, p_summary=summary, p_bundle=bundle, p_copy=ids)
    )
