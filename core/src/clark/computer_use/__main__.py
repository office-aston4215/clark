"""`python -m clark.computer_use`: the `computer-use` process, listening on 127.0.0.1:CONTROL_PORT."""

from clark.computer_use import server
from clark.device import overlay
from clark.kernel.proc import run_process
from clark.screen import capture, control, notice
from clark.screen.desktop import WindowsDesktop


async def main(db) -> None:
    capture.physical_pixels_process()  # before any window, capture or UI Automation work
    notice.card = overlay.control_notice  # this process draws nothing itself: the Clark app shows the 3 s warning
    desktop = await control.on_screen(WindowsDesktop)  # its UI Automation objects live on the screen thread
    await server.serve(db, desktop)


if __name__ == "__main__":
    run_process("computer-use", main)
