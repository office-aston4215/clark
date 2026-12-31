"""Media ducking during a voice conversation (D-DO): other apps' audio sessions fall to DUCK_LEVEL of their own level
over DUCK_DOWN_MS and come back over DUCK_UP_MS.

The own levels are saved to DUCK_PATH (temp file + replace) before any fade and the file is removed after a full
restore, so a crash between `down` and `up` leaves it and the next `device` start restores (`restore_saved`). Clark's
own audio sessions are never touched. A session that is gone or fails is logged and skipped, never an error of the
conversation. One Ducker task runs at a time: `down` and `up` each cancel the one running; a saved level is never
overwritten, so a second `down` (or an `up` that cut a fade short) cannot save a lowered level as the session's own.
"""

import asyncio
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path

from clark.common.runtime import DATA_ROOT

log = logging.getLogger("clark.device")

DUCK_LEVEL = 0.2  # other apps' audio during a conversation, as a fraction of its own level (D-DO)
DUCK_DOWN_MS = 400
DUCK_UP_MS = 800
DUCK_STEP_MS = 20
DUCK_PATH = DATA_ROOT / "runtime" / "duck.json"


class Ducker:
    """`sessions`: `list()` of objects with `id`, `pid` and a settable `level`, and `watch(created)` (new sessions, any
    thread) returning its stop; by default Core Audio's (`audio.Sessions`)."""

    def __init__(self, sessions=None, *, sleep=asyncio.sleep, path: Path = DUCK_PATH, pid: int | None = None):
        if sessions is None:
            from clark.screen import audio  # comtypes: Windows only

            sessions = audio.Sessions()
        self.sessions, self.sleep, self.path, self.pid = sessions, sleep, path, os.getpid() if pid is None else pid
        self.saved: dict[str, float] = {}  # instance id -> its own level
        self.ducked = False
        self._latest: asyncio.Task | None = None  # the newest caller of down() / up()
        self._lock = asyncio.Lock()  # one body at a time, whatever the order tasks wake in
        self._stop: Callable[[], None] | None = None

    async def _take(self) -> None:
        """The newest caller supersedes the one before (cancelled), then waits for the lock until that body has
        ended."""
        previous, self._latest = self._latest, asyncio.current_task()
        if previous is not None and previous is not self._latest and not previous.done():
            previous.cancel()
        await self._lock.acquire()

    def _live(self) -> dict[str, object] | None:
        """The sessions but this process's; None when they could not be listed (not the same as none)."""
        try:
            return {s.id: s for s in self.sessions.list() if s.pid != self.pid}
        except Exception:
            log.warning("audio sessions could not be listed", exc_info=True)
            return None

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.saved), encoding="utf-8")
        os.replace(tmp, self.path)

    def _save(self, live: dict[str, object]) -> list[tuple[object, float]]:
        """Saves the own level of each session not saved yet; the sessions to lower, with their levels."""
        fresh = []
        for sid, s in live.items():
            if sid in self.saved:
                continue
            try:
                self.saved[sid] = float(s.level)  # pyright: ignore[reportAttributeAccessIssue]
            except Exception:
                log.warning("audio session %s skipped: its level is unreadable", sid, exc_info=True)
                continue
            fresh.append(s)
        return fresh

    async def _fade(self, targets: list[tuple[object, float]], ms: int) -> set[str]:
        """Each (session, level to reach), from where it is now; one sleep a step for all. The ids that failed."""
        moving, failed = [], set()
        for s, end in targets:
            try:
                moving.append((s, float(s.level), end))  # pyright: ignore[reportAttributeAccessIssue]
            except Exception:
                log.warning("audio session skipped in a fade", exc_info=True)
                failed.add(s.id)  # pyright: ignore[reportAttributeAccessIssue]
        steps = ms // DUCK_STEP_MS
        for k in range(1, steps + 1):
            for item in list(moving):
                s, start, end = item
                try:
                    s.level = start + (end - start) * k / steps  # pyright: ignore[reportAttributeAccessIssue]
                except Exception:
                    log.warning("audio session skipped in a fade", exc_info=True)
                    moving.remove(item)
                    failed.add(s.id)  # pyright: ignore[reportAttributeAccessIssue]
            await self.sleep(DUCK_STEP_MS / 1000)
        return failed

    async def down(self) -> None:
        await self._take()
        try:
            await self._down()
        finally:
            self._lock.release()

    async def _down(self) -> None:
        self.ducked = True
        if self._stop is None:
            loop = asyncio.get_running_loop()

            def created(s) -> None:  # on a Core Audio thread
                loop.call_soon_threadsafe(self._adopt, s)

            try:
                self._stop = self.sessions.watch(created)
            except Exception:
                log.warning("new audio sessions cannot be watched", exc_info=True)
        live = self._live() or {}
        self._save(live)
        if self.saved:
            self._write()  # before any fade
        await self._fade(
            [(s, self.saved[sid] * DUCK_LEVEL) for sid, s in live.items() if sid in self.saved], DUCK_DOWN_MS
        )

    def _adopt(self, s) -> None:
        """A session that started while ducked: saved and lowered at once."""
        if not self.ducked or s.pid == self.pid or s.id in self.saved:
            return
        if self._save({s.id: s}):
            self._write()
            try:
                s.level = self.saved[s.id] * DUCK_LEVEL
            except Exception:
                log.warning("new audio session skipped", exc_info=True)

    async def up(self) -> None:
        await self._take()
        try:
            await self._up()
        finally:
            self._lock.release()

    async def _up(self) -> None:
        self.ducked = False
        if self._stop is not None:
            stop, self._stop = self._stop, None
            try:
                stop()
            except Exception:
                log.warning("stopping the audio session watch failed", exc_info=True)
        if not self.saved:
            return
        live = self._live()
        if live is None:
            return  # the record stays: the next start restores
        failed = await self._fade([(s, self.saved[sid]) for sid, s in live.items() if sid in self.saved], DUCK_UP_MS)
        # a session whose last step failed stays on record unless it is gone; the others were restored or are gone
        now = self._live()
        keep = {sid for sid in failed if now is None or sid in now}
        self.saved = {sid: level for sid, level in self.saved.items() if sid in keep}
        self._rewrite()

    def _rewrite(self) -> None:
        if self.saved:
            self._write()
        else:
            self.path.unlink(missing_ok=True)

    def restore_saved(self) -> None:
        """At `device` start: a file left by a crash sets each listed session that still exists to its saved level."""
        if not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            assert isinstance(saved, dict)
            levels = {str(k): float(v) for k, v in saved.items()}
        except (OSError, ValueError, AssertionError, TypeError):
            log.warning("%s is unreadable and was removed; other apps' volume was not restored", self.path)
            self.path.unlink(missing_ok=True)
            return
        live = self._live()
        if live is None:
            return  # the file stays for the next start
        self.saved = {}
        for sid, s in live.items():
            if sid in levels:
                try:
                    s.level = levels[sid]  # pyright: ignore[reportAttributeAccessIssue]
                except Exception:
                    log.warning("audio session %s was not restored", sid, exc_info=True)
                    self.saved[sid] = levels[sid]  # still on record
        self._rewrite()
