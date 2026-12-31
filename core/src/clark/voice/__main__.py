"""`python -m clark.voice`: the `voice` process, listening on 127.0.0.1:VOICE_PORT."""

import logging

from clark.kernel.compute import ModelsMissing
from clark.kernel.proc import core_error, run_process
from clark.voice import server
from clark.voice.local_stt import LocalStt
from clark.voice.local_tts import LocalTts

log = logging.getLogger(__name__)


async def main(db) -> None:
    """The local models load before the listener opens. Without them `voice` runs without local STT
    and TTS (the cloud entries still work) and tells Core once per start."""
    stt, tts = LocalStt(db), LocalTts(db)
    try:
        await stt.load()
        await tts.load()
    except ModelsMissing as e:
        log.error("local STT and TTS are off: %s", e)
        stt = tts = None
        try:
            await core_error(db, f"Voice: local STT and TTS are off. {e}")
        except Exception:
            log.exception("reporting the missing voice models failed")
    await server.serve(db, local_stt=stt, local_tts=tts)


if __name__ == "__main__":
    run_process("voice", main)
