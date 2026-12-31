"""The hosted sign-in project's URL lives in four places (the migration sets it in the database); they must agree."""

from pathlib import Path

from clark.common import config, hosted

ROOT = Path(__file__).parents[2]
FILES = (
    "supabase/migrations/010000_v1_0_0.sql",
    "clients/android/app/src/main/java/com/aston4215/clark/link/Hosted.kt",
    "worker/clark-hub/wrangler.toml",
)


def test_hosted_url_is_the_same_everywhere():
    for path in FILES:
        assert hosted.HOSTED_URL in (ROOT / path).read_text(encoding="utf-8"), path


def test_the_apps_and_python_name_the_same_tunnel():
    lines = (ROOT / "clients/android/gradle.properties").read_text(encoding="utf-8").splitlines()
    assert f"clark.apiHost={config.API_HOST}" in lines
