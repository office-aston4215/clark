"""The tunnel routes worker/clark-hub gives, the list in docs/environment.md and the ports Clark listens on are one."""

import re

from clark.common.runtime import REPO_ROOT
from clark.memory.server import app as memory
from clark.protocol import device_endpoints, ui
from clark.trigger import hooks

ROUTES = [("^/devices", device_endpoints.PORT), ("^/hooks/", hooks.PORT), ("^/mem", memory.PORT), ("^/ui", ui.PORT)]


def test_the_document_names_every_route():
    text = (REPO_ROOT / "docs/environment.md").read_text(encoding="utf-8")
    written = re.findall(r"path `(\^/[^`]+)` -> `http://localhost:(\d+)`", text)
    assert [(path, int(port)) for path, port in written] == ROUTES


def test_the_hub_gives_a_new_main_pc_every_route_but_memory():
    text = (REPO_ROOT / "worker/clark-hub/address.js").read_text(encoding="utf-8")
    shown = re.search(r"export const ROUTES = \[(.*?)\n\];", text, re.DOTALL)
    assert shown, "address.js has no ROUTES"
    pairs = re.findall(r'\["(\^/[^"]+)", (\d+)\]', shown[1])
    assert [(path, int(port)) for path, port in pairs] == [r for r in ROUTES if r[0] != "^/mem"]
