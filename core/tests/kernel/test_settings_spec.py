# core/tests/kernel/test_settings_spec.py
import pytest
from pydantic import ValidationError

from clark.kernel.settings_spec import SPEC

GOOD = [
    ("tasks.stall_seconds", 120),
    ("tasks.report_after_restarts", 3),
    ("agents.loop_report_after", 20),
    ("backup.at", "04:00"),
    ("backup.at", "23:59"),
    ("backup.keep", 3),
    ("memory.bundle", {"days": 7, "facts": 40, "entities": 20, "episodes": 30, "contradictions": 10}),
    ("memory.bundle", {"days": 1, "facts": 0, "entities": 0, "episodes": 0, "contradictions": 0}),
    ("memory.model", None),
    ("memory.model", {"provider": "anthropic", "model": "claude-opus-4-5"}),
    (
        "memory.model",
        {"provider": "openai", "model": "qwen", "base_url": "http://127.0.0.1:8080/v1", "credential": "lan"},
    ),
    ("mem.rate_per_minute", 60),
    ("notify.ladder_seconds", 300),
    ("notify.busy_calendars", []),
    ("notify.busy_calendars", [{"account": "a@example.com", "calendar": "primary"}]),
    ("notify.quiet_hours", None),
    ("notify.quiet_hours", {"from": "23:00", "to": "07:00"}),
    ("home.setup_hidden", True),
    ("call.ring_seconds", 30),
    ("call.retry_seconds", 300),
    ("call.silence_seconds", 2.5),
    ("call.connect_seconds", 15),
    ("web.search_model", "gemini-3.8-flash"),
    ("schedules.default_timezone", "Asia/Seoul"),
    ("hooks.public_url", "https://clark-api.aston4215.com/hooks"),
    ("mcp.shared", []),
    ("mcp.shared", ["echo"]),
]
BAD = [
    ("tasks.stall_seconds", 0),
    ("tasks.stall_seconds", "120"),
    ("tasks.stall_seconds", 1.5),
    ("tasks.report_after_restarts", 0),
    ("agents.loop_report_after", None),
    ("backup.keep", True),
    ("backup.at", "4pm"),
    ("backup.at", "25:00"),
    ("backup.at", 400),
    ("memory.bundle", {"days": 7}),
    ("memory.bundle", {"days": 0, "facts": 1, "entities": 1, "episodes": 1, "contradictions": 1}),
    ("memory.bundle", {"days": 7, "facts": 40, "entities": 20, "episodes": 30, "contradictions": 10, "extra": 1}),
    ("memory.model", "anthropic/claude-opus-4-5"),
    ("memory.model", {"provider": "acme", "model": "x"}),
    ("memory.model", {"provider": "anthropic", "model": ""}),
    ("memory.model", {"provider": "openai", "model": "qwen", "base_url": "http://127.0.0.1:8080/v1"}),
    ("memory.model", {"provider": "anthropic", "model": "x", "base_url": "http://h/v1", "credential": "c"}),
    ("memory.model", {"provider": "anthropic", "model": "x", "region": "eu"}),
    ("mem.rate_per_minute", -1),
    ("notify.ladder_seconds", 0),
    ("notify.busy_calendars", [{"account": "a@example.com"}]),
    ("notify.busy_calendars", {"account": "a", "calendar": "primary"}),
    ("notify.quiet_hours", {"from": "23:00", "to": "23:00"}),
    ("notify.quiet_hours", {"from": "11pm", "to": "07:00"}),
    ("notify.quiet_hours", {"from": "23:00"}),
    ("home.setup_hidden", 1),
    ("call.ring_seconds", 0),
    ("call.retry_seconds", float("inf")),
    ("call.silence_seconds", "20"),
    ("web.search_model", ""),
    ("schedules.default_timezone", "Mars/Base"),
    ("schedules.default_timezone", ""),
    ("hooks.public_url", "ftp://example.com/hooks"),
    ("hooks.public_url", "https://example.com/hooks/"),
    ("hooks.public_url", "example.com/hooks"),
]


def test_spec_names_the_raw_settings():
    assert {key for key, _ in GOOD} == set(SPEC)


@pytest.mark.parametrize(("key", "value"), GOOD)
def test_sane_values_pass(key, value):
    SPEC[key].validate_python(value, strict=True)


@pytest.mark.parametrize(
    "model",
    [
        {"provider": "anthropic", "model": "claude-opus-4-5"},
        {"provider": "openai", "model": "qwen", "base_url": "http://127.0.0.1:8080/v1", "credential": "lan"},
    ],
)
def test_memory_model_takes_every_pair_clark_writes(model):
    """The pair object Clark itself builds (the Agents page's agent.add|edit, read by `setup/run.py` for
    `memory.model` too) always passes: a check that refused Clark's own value would be a bug."""
    from clark.ui_api.agents import AgentValues, _values

    SPEC["memory.model"].validate_python(_values(AgentValues(model=model))["model"], strict=True)


@pytest.mark.parametrize(("key", "value"), BAD)
def test_insane_values_are_refused(key, value):
    with pytest.raises(ValidationError):
        SPEC[key].validate_python(value, strict=True)
