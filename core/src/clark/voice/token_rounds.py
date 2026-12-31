"""Rounds of fresh provider tokens for the devices: the settings' entries, one token each, the key
behind each token (for the keys' budgets, D-FY) and the report of a failed entry. The tokens are made in `tokens`."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel

from clark.kernel import proc
from clark.kernel.keys import KeyStore, NoKey
from clark.protocol.contracts import Positions, Tokens, TokensWanted
from clark.voice import providers, tokens

log = logging.getLogger(__name__)


class TokenRounds:
    def __init__(self, db, to_device: Callable[[str, BaseModel], Awaitable[None]]):
        self.db, self.to_device = db, to_device
        self.served: dict[tuple[str, str, str], str | None] = {}  # (device id, kind, provider) -> its token's key
        self.failures = proc.OncePerRun()

    async def entries(self) -> tuple[list[providers.VoiceEntry], list[providers.VoiceEntry]]:
        stt, tts = await asyncio.gather(self.db.setting("voice.stt"), self.db.setting("voice.tts"))
        return providers.parse(stt), providers.parse(tts)

    async def round(self, device_id: str, want: TokensWanted | None = None) -> None:
        """Fresh tokens to the device: every entry, or only the positions `want` names (the others None). A failed
        entry is None and reported to Core once per run of failures (D-R).
        A round that fails as a whole still answers `want` (each asked position None): the device waits for it."""
        failed: list[str] = []

        async def token(kind: Literal["stt", "tts"], i: int, entry: providers.VoiceEntry):
            if entry.provider in ("local", "system") or (want and i not in getattr(want, kind)):
                return None
            try:
                store = KeyStore(self.db)
                made = await tokens.mint(entry, kind, store)
                self.served[device_id, kind, entry.provider] = store.served
                return made
            except Exception as e:  # noqa: BLE001 - any failure skips the entry for the next
                # Never the exception's text from a response body: the type, and the status when there is one.
                status = getattr(getattr(e, "response", None), "status_code", None)
                why = "no usable key" if isinstance(e, NoKey) else status or type(e).__name__
                failed.append(f"voice.{kind} entry {i + 1} ({entry.provider}): {why}")
                return None

        answers = Positions(stt=want.stt, tts=want.tts) if want is not None else None  # the device matches exactly
        try:
            stt, tts = await self.entries()
            minted = await asyncio.gather(
                *(token("stt", i, e) for i, e in enumerate(stt)), *(token("tts", i, e) for i, e in enumerate(tts))
            )
            message = Tokens(stt=minted[: len(stt)], tts=minted[len(stt) :], answers=answers)
        except Exception:
            if answers is not None:
                await self.to_device(device_id, Tokens(stt=[], tts=[], answers=answers))
            raise  # `Voice._spawn` logs it
        await self.to_device(device_id, message)
        if failed:
            log.warning("voice tokens: %s", "; ".join(failed))
            body = "Voice: no token for " + "; ".join(failed) + ". The devices use the next entry."
            try:
                await self.failures.failed(lambda: proc.core_error(self.db, body))
            except Exception:
                log.exception("voice token failure not reported")
        elif want is None:  # a partial round may have skipped the failing entry: it ends nothing
            self.failures.ok()
