"""Installation data paths, independent of imports from process orchestration.

The installed config's data_dir selects it, else this checkout's data/. Existing installations retain their data until
an explicit relocation; no import creates, moves or deletes directories.
"""

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]  # shared/src/clark/common/runtime.py


def data_root() -> Path:
    # No environment override: this PC's user environment has CLARK_DATA_DIR from the previous Clark, whose data
    # this Clark must never use (docs/environment.md).
    selected = None
    config = Path(os.environ.get("LOCALAPPDATA", "")) / "Clark" / "config.json"
    if config.is_file():
        selected = json.loads(config.read_text(encoding="utf-8")).get("data_dir")
    path = Path(selected) if selected else REPO_ROOT / "data"
    if not path.is_absolute():
        raise ValueError("Clark's data directory must be an absolute path")
    return path


DATA_ROOT = data_root()
