"""One call to write an audit_log row. The actor is the connection's (`Db.connect(cfg, actor)`) unless given."""

import logging

from clark.kernel.db import Db

log = logging.getLogger(__name__)


async def audit(
    db: Db, action: str, target: str | None = None, details: dict | None = None, *, actor: str | None = None
) -> None:
    """Never raises: a lost audit row is logged, it must not stop the action it records. `details` never holds a
    secret."""
    try:
        await db.rpc("audit_write", p_action=action, p_target=target, p_details=details or {}, p_actor=actor)
    except Exception:
        log.exception("audit %s failed", action)
