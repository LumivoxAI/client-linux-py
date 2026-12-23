"""Best-effort local timing, independent of conversation timers and wire state."""

import re
import time

from lumivox_core.logger import Logger

_ROOM = re.compile(r"lumivox-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class TurnLatency:
    def __init__(self, logger: Logger) -> None:
        self._logger = logger
        self._room_tag: str | None = None
        self._local_end: float | None = None
        self._local_queue = 0
        self._remote_end: float | None = None
        self._sequence = 0
        self._local_active = False
        self._remote_active = False
        self._last_accept = -1.0
        # An asynchronous speaker submission must not consume a newer turn.
        self.generation = 0

    def room(self, name: str) -> None:
        self._room_tag = name[-8:] if _ROOM.fullmatch(name) else None

    def remote(self, speaking: bool) -> None:
        self.generation += 1
        if speaking:
            # Cold admission can deliver the first start after local speech ended.
            # A *new* start after a pending end supersedes that earlier answer.
            if self._remote_end is not None and not self._local_active:
                self._local_end = None
            self._remote_end = None
        else:
            self._sequence += 1
            if self._remote_active or self._local_end is not None:
                self._remote_end = time.monotonic()
        self._remote_active = speaking

    def local(self, speech: bool, end_time: float, mic_samples: int) -> None:
        if speech and end_time <= self._last_accept:
            return  # A delayed decision for a reply already observed.
        if speech:
            if not self._local_active:
                self.generation += 1
                if self._remote_end is not None and end_time > self._remote_end:
                    self._remote_end = None
            self._local_end = end_time
            self._local_queue = mic_samples
        self._local_active = speech

    def discontinue(self) -> None:
        self._local_end = None
        self._local_active = False
        self.generation += 1

    def accepted(self, now: float, mic_samples: int, playback_seconds: float) -> None:
        local, remote = self._local_end, self._remote_end
        if self._local_active or self._remote_active or (local is None and remote is None):
            return
        self._last_accept = now
        self._local_end = self._remote_end = None
        self._logger.info(
            "turn_latency",
            room_tag=self._room_tag,
            speech_end=self._sequence if remote is not None else None,
            local_speech_end_to_accept_ms=round((now - local) * 1000, 1) if local is not None else None,
            speech_end_to_accept_ms=round((now - remote) * 1000, 1) if remote is not None else None,
            mic_queue_at_speech_end_ms=round(self._local_queue / 16, 1) if local is not None else None,
            mic_queue_ms=round(mic_samples / 16, 1),
            playback_queue_ms=round(playback_seconds * 1000, 1),
        )
