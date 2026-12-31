"""`clark.common.__version__` is the packages' one version: hatch reads it for each member; the workspace root is not
built, so its pyproject.toml repeats it."""

import tomllib
from pathlib import Path

from clark.common import __version__

ROOT = Path(__file__).parents[2]


def test_every_package_has_the_one_version():
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert root["project"]["version"] == __version__
    for member in root["tool"]["uv"]["workspace"]["members"]:
        project = tomllib.loads((ROOT / member / "pyproject.toml").read_text(encoding="utf-8"))
        assert project["project"]["dynamic"] == ["version"] and "version" not in project["project"]
        source = ROOT / member / project["tool"]["hatch"]["version"]["path"]
        assert source.resolve() == (ROOT / "shared/src/clark/common/__init__.py").resolve()
