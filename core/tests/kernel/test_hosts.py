"""What the OAuth sign-ins and the MCP server compare hosts with comes from config.json (clark.common.config)."""

import json
import os
import subprocess
import sys

import pytest

SHOW = """
import json
from clark.agent import mcp_client
from clark.kernel import google
from clark.memory.server import app
print(json.dumps([mcp_client.MCP_REDIRECT, google.REDIRECT, app.RESOURCE_URL, app.CONSENT_ORIGIN, app.CORS]))
"""


@pytest.mark.parametrize(
    ("stored", "api", "site"),
    [
        ({}, "https://clark.aston4215.com", "https://aston4215.com"),
        (
            {"api_host": "api.example.com", "site": "https://example.com"},
            "https://api.example.com",
            "https://example.com",
        ),
    ],
)
def test_redirects_resource_and_consent_origin(tmp_path, stored, api, site):
    (tmp_path / "Clark").mkdir()
    (tmp_path / "Clark" / "config.json").write_text(json.dumps(stored), encoding="utf-8")
    env = os.environ | {"LOCALAPPDATA": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", SHOW], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [
        f"{api}/ui/mcp/callback",
        f"{api}/ui/google/callback",
        f"{site}/projects/clark/clark-mem",
        site,
        {"Access-Control-Allow-Origin": site, "Vary": "Origin"},
    ]
