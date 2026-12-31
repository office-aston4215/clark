"""WebSocket listener logging policy shared by the process adapters."""

import logging


def quiet_alive(record: logging.LogRecord) -> bool:
    """False for websockets' line on the `/alive` answer, the only 200 this listener gives: the self-probe asks every
    heartbeat. Real rejections (404) still log. False too for a connection closed before it asked anything (the Windows
    app looking whether the port is open), which websockets logs as an error with three tracebacks."""
    if record.exc_info and record.exc_info[1] and isinstance(record.exc_info[1].__cause__, EOFError):
        return False
    return record.getMessage() != "connection rejected (200 OK)"
