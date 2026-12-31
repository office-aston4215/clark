"""The ui-api contract: the committed samples match the models, and both sides refuse what breaks it."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from clark.protocol import ui

ROOT = Path(__file__).resolve().parents[2] / "contracts" / "ui"


def test_committed_samples_match_the_models():
    """Fails when a model changed without `ui.export(Path("contracts/ui"))` being run and committed."""
    for name, text in ui.files().items():
        assert (ROOT / name).read_text(encoding="utf-8") == text, name
    samples = [n.split("/")[1] for n in ui.files() if n.startswith("samples/")]
    assert sorted(p.name for p in (ROOT / "samples").iterdir()) == sorted(samples)


def test_every_sample_parses_on_its_side():
    app_types = {"hello", "auth", "call", "watch", "unwatch", "patches"}
    for sample in ui.SAMPLES:
        adapter = ui.app_message if sample.type in app_types else ui.api_message
        assert adapter.validate_json(sample.model_dump_json()) == sample


def test_an_unknown_field_breaks_the_contract():
    with pytest.raises(ValidationError):
        ui.app_message.validate_json('{"type": "unwatch", "request": "00000000-0000-4000-8000-000000000001", "x": 1}')


def test_tokens_never_print():
    assert "not a secret" not in repr(ui.Hello(token="not a secret", device_id=ui.SAMPLE_ID, protocol="0"))
