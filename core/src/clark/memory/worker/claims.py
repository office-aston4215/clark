"""Keep a worker's unique claim alive while models or voice arbitration take time."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

log = logging.getLogger(__name__)
RENEW_SECONDS = 60


@asynccontextmanager
async def held(db, token: str):
    async def renew():
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            try:
                await db.rpc("worker_claim_renew", p_by=token)
            except Exception:
                # Completion is fenced in SQL even if a network outage outlasts the lease.
                log.exception("Could not renew memory worker claims")

    task = asyncio.create_task(renew())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
