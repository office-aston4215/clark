"""`python -m clark.device_link`: the device WebSocket on 127.0.0.1:56330."""

from clark.device_link import server
from clark.kernel.proc import run_process


async def main(db) -> None:
    await server.serve(db)


if __name__ == "__main__":
    run_process("device-link", main)
