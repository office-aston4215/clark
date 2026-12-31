"""What the open conversation hears and speaks with: the entries its `TalkStart` named and the ones the device reports
in use, for the local TTS voice of its sentences, a failed entry's name and the keys' budgets (D-FY)."""

import logging
from collections.abc import Callable, Coroutine, Mapping
from datetime import datetime

from clark.common.text import printable
from clark.kernel import budget, proc
from clark.protocol.contracts import ProviderFailed
from clark.voice.providers import VoiceEntry

log = logging.getLogger(__name__)


class EntriesInUse:
    """`served`: (device id, kind, provider) -> the key behind the device's token (`TokenRounds.served`)."""

    def __init__(
        self,
        db,
        clock: Callable[[], datetime],
        served: Mapping[tuple[str, str, str], str | None],
        spawn: Callable[[Coroutine, str], None],
    ):
        self.db, self.clock, self.served, self.spawn = db, clock, served, spawn
        self.stt: list[VoiceEntry] = []  # the open conversation's `TalkStart.stt`
        self.tts: list[VoiceEntry] = []  # and `TalkStart.tts`
        self.tts_index, self.opened = 0, clock()
        self.heard_by: str | None = None  # the STT provider of the conversation's last words

    def open(self, stt: list[VoiceEntry], tts: list[VoiceEntry]) -> None:
        """Until the device says which TTS entry it uses (`TtsUsing`), sentences follow the talk's first entry."""
        self.stt, self.tts = stt, tts
        self.tts_index, self.heard_by, self.opened = 0, None, self.clock()

    def speaking_with(self, index: int) -> None:
        if 0 <= index < len(self.tts):
            self.tts_index = index

    @property
    def local_voice(self) -> str | None:
        """The local TTS voice of the entry in use; None: the device makes the sound."""
        entry = self.tts[self.tts_index] if self.tts else None
        return entry.speaker() if entry is not None and entry.provider == "local" else None

    def speech_key(self, device_id: str) -> str | None:
        """The key a sentence the device says now is billed to: ElevenLabs counts characters."""
        if self.tts and self.tts[self.tts_index].provider == "elevenlabs":
            return self.served.get((device_id, "tts", "elevenlabs"))
        return None

    def count_speech(self, key: str, characters: int) -> None:
        self.spawn(budget.note(self.db, key, characters), "counting speech")

    def count_hearing(self, device_id: str) -> None:
        """At the close. Azure bills the sound it is sent: the microphone, for as long as the conversation is open.
        ponytail: the whole conversation counts for the entry that heard last; a switch in the middle is not split."""
        by = self.heard_by or (self.stt[0].provider if self.stt else None)
        if by == "azure" and (key := self.served.get((device_id, "stt", by))):
            hours = (self.clock() - self.opened).total_seconds() / 3600
            self.spawn(budget.note(self.db, key, hours), "counting hearing")

    async def failed(self, device_name: str, message: ProviderFailed) -> None:
        """A device's cloud entry failed (D-I4): to Core as an error. The device sends one per run of the same failure
        (D-R); its name and `why` come from the device, so each is one printable line."""
        entries = self.stt if message.kind == "stt" else self.tts
        provider = entries[message.index].provider if 0 <= message.index < len(entries) else "unknown"
        body = (
            f"Voice: on device {printable(device_name, newlines=False)}, voice.{message.kind} entry "
            f"{message.index + 1} ({provider}) failed: {printable(message.why, newlines=False)}. "
            "The device uses the next entry."
        )
        log.warning("%s", body)
        try:
            await proc.core_error(self.db, body)
        except Exception:
            log.exception("a device's provider failure not reported")
