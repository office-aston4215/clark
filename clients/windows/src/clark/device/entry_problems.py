"""The current problem of each provider entry of the conversations here: logged, and told to `voice`, once per run of
the same failure, until the entry works again (D-R). The runs go on across conversations."""

import logging
from collections.abc import Callable

from pydantic import BaseModel

from clark.device.cloud import ProviderError
from clark.device.provider_tokens import Kind
from clark.protocol.contracts import ProviderEntry, ProviderFailed

log = logging.getLogger("clark.device")


class EntryProblems:
    def __init__(self, send: Callable[[BaseModel], bool]):
        self.send = send
        # (kind, entry position, or None for the kind as a whole) -> its current problem
        self.current: dict[tuple[str, int | None], str] = {}

    def note(self, kind: Kind, i: int | None, problem: str) -> bool:
        """Of entry `i` (None: of the kind as a whole); True when new."""
        if self.current.get((kind, i)) == problem:
            return False
        log.warning("%s", problem)
        self.current[(kind, i)] = problem
        return True

    def failed(self, kind: Kind, i: int, entry: ProviderEntry, e: Exception) -> None:
        why = str(e) if isinstance(e, ProviderError) else type(e).__name__  # never an SDK's text: it may quote a token
        if self.note(kind, i, f"voice.{kind} entry {i + 1} ({entry.provider}) failed: {why}"):
            self.send(ProviderFailed(kind=kind, index=i, why=why))  # `voice` tells Core (D-I4)

    def works(self, kind: Kind, i: int, entry: ProviderEntry) -> None:
        """The runs of failures of this entry, and of the kind as a whole, are over."""
        if [self.current.pop(key) for key in ((kind, i), (kind, None)) if key in self.current]:
            log.info("voice.%s: using entry %s (%s)", kind, i + 1, entry.provider)
