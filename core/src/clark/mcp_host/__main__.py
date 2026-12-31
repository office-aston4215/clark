"""`python -m clark.mcp_host`: the `mcp-host` process, listening on 127.0.0.1:PORT."""

from clark.kernel.proc import run_process
from clark.mcp_host.server import main

if __name__ == "__main__":
    run_process("mcp-host", main)
