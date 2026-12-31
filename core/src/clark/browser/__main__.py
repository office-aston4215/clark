"""`python -m clark.browser`: the `browser` process, listening on 127.0.0.1:BROWSER_PORT."""

from clark.browser import server
from clark.kernel.proc import run_process

if __name__ == "__main__":
    run_process("browser", server.main)
main = server.main  # what `clark run browser` starts
