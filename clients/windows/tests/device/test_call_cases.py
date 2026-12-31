"""contracts/device/call_cases.json: when a call rings; the Android `callPlan` must agree (CallsTest reads it)."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from clark.device import toast
from clark.protocol.contracts import NotifyState

CONTRACTS = Path(__file__).parents[4] / "contracts/device"
CASES = json.loads((CONTRACTS / "call_cases.json").read_text(encoding="utf-8"))
STATE = json.loads((CONTRACTS / "samples/notify.json").read_text(encoding="utf-8"))["state"]


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.fromisoformat(CASES["now"]).astimezone(tz)


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["name"])
def test_call_case(case, monkeypatch):
    monkeypatch.setattr(toast, "datetime", Frozen)
    state = NotifyState.model_validate({**STATE, "call": case["call"]})
    rings = any(a.incoming for a in toast.toasts_for(state, {}))
    assert rings == case["rings"]
