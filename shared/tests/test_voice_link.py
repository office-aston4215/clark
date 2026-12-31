import pytest
from pydantic import ValidationError

from clark.protocol import voice_link as v

ID = "00000000-0000-4000-8000-000000000001"


def test_core_and_voice_messages_round_trip():
    for m in (
        v.CoreSpan(message_id=ID, reply_to=None, text="Hi.", start=True, end=False),
        v.CoreTurn(running=True),
        v.CoreStop(),
    ):
        assert v.from_core.validate_json(m.model_dump_json()) == m
    for m in (
        v.VoiceOwner(message_id=ID),
        v.VoiceStop(),
        v.VoiceCut(message_id=ID, heard=5),
        v.VoiceState(open=True, device_name=None),
        v.VoiceCall(),
    ):
        assert v.to_core.validate_json(m.model_dump_json()) == m


def test_unknown_field_and_wrong_direction_refused():
    with pytest.raises(ValidationError):
        v.to_core.validate_json('{"type": "voice_stop", "x": 1}')
    with pytest.raises(ValidationError):
        v.from_core.validate_json('{"type": "voice_stop"}')
