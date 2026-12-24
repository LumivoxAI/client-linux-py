"""Room-local timing evidence. Reliable signalling and decoded audio have no shared position."""

import re
import time
import asyncio
from dataclasses import dataclass

from lumivox_core.logger import Logger

from .positions import Positions
from .telemetry import Telemetry

_ROOM = re.compile(r"lumivox-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_LIMIT = 64
_TTL = 120_000_000_000


@dataclass(slots=True)
class Boundary:
    at: int
    low: int
    high: int
    reason: str | None
    gap: int | None
    missing: int | None


@dataclass(slots=True)
class Onset:
    at: int
    speech_end: int
    mic_queue: int
    playback_queue: float
    progress: asyncio.Task[tuple[int | None, str | None]]


@dataclass(slots=True)
class Reply:
    created: int
    begun: bool = False
    terminal: str = ""
    turn: int = 0
    speech_end: int = 0
    onset: Onset | None = None
    reason: str | None = None
    timeout: asyncio.TimerHandle | None = None


class TurnLatency:
    def __init__(self, logger: Logger, *, wake: bool = False) -> None:
        self._logger = logger
        self.telemetry: Telemetry | None = None
        self._mode = "wake_vad" if wake else "level"
        self._room_tag: str | None = None
        self.positions = Positions(level=not wake)
        self._ends: dict[int, Boundary] = {}
        self._start = 0
        self._end = 0
        self._last = 0
        self._pending: dict[int, Reply] = {}
        self._orphan: Onset | None = None
        self._claimed = 0
        self._ambiguous = 0
        self._last_sound = 0
        self._cut = 0

    def room(self, name: str) -> None:
        self._room_tag = name[-8:] if _ROOM.fullmatch(name) else None

    def remote(self, speaking: bool, number: int) -> bool:
        """Return whether the live conversation clock may consume this transition."""
        if speaking:
            if number <= max(self._start, self._end):
                return False
            self._start = number
            return True
        if number <= self._end or number < self._start:
            return False
        paired = self._start == number
        previous = self._ends.get(number - 1)
        reason = None if paired else "missing_start"
        if number != self._end + 1:
            reason = "speech_gap"
        if len(self._ends) >= _LIMIT:
            del self._ends[next(iter(self._ends))]
        p = self.positions
        self._ends[number] = Boundary(
            time.monotonic_ns(), previous.high if previous else 0, p.forwarded, reason, p.gap_frames, p.missing_frames
        )
        p.gap_frames = p.missing_frames = None
        p.seal()
        self._end = number
        return paired

    def interrupt(self) -> None:
        self._cut = time.monotonic_ns()
        for item in self._pending.values():
            if not item.terminal or item.onset is None or not item.onset.progress.done():
                item.reason = "interrupted"
        if self._orphan:
            self._orphan.progress.cancel()
            self._orphan = None

    def reply(self, kind: str, number: int, turn: int, speech_end: int) -> None:
        now = time.monotonic_ns()
        item = self._pending.get(number)
        if item is None:
            if number <= self._last:
                return
            if len(self._pending) >= _LIMIT:
                self._finish(next(iter(self._pending)), "evicted")
            item = Reply(now)
            if number != self._last + 1:
                item.reason = "reply_gap"
            for previous in self._pending.values():
                if not previous.terminal or previous.onset is None:
                    previous.reason = item.reason = "overlap"
            self._pending[number] = item
            self._last = number
            item.timeout = asyncio.get_running_loop().call_later(120, self._finish, number, "missing_terminal")
        if kind == "begin":
            if item.begun:
                return
            item.begun = True
            if item.terminal:
                item.reason = "reordered"
            if self._orphan is not None:
                orphan, self._orphan = self._orphan, None
                if orphan.speech_end != self._end or orphan.at <= self._cut or now - orphan.at > _TTL:
                    orphan.progress.cancel()
                else:
                    item.onset = orphan
        else:
            if item.terminal:
                if (kind, turn, speech_end) != (item.terminal, item.turn, item.speech_end):
                    item.reason = "conflict"
                return
            item.terminal, item.turn, item.speech_end = kind, turn, speech_end
            if item.timeout:
                item.timeout.cancel()
            # Short replies may be fully published before the first decoded frame arrives.
            item.timeout = asyncio.get_running_loop().call_later(1.5, self._finish, number, "missing_audio")
            if kind == "cancel":
                self._cut = now
                item.reason = "cancelled"
        self._resolve(number)

    def starts_audio(self, now: int) -> tuple[int, int] | None:
        # Silence alone never opens another reply. Snapshot both IDs before a blocking submit.
        quiet = now - self._last_sound >= 150_000_000
        self._last_sound = now
        if not quiet:
            return None
        item = self._pending.get(self._last)
        if item:
            return (self._last, self._end) if item.onset is None else None
        if self._end <= self._claimed:
            return None
        if self._orphan and self._orphan.speech_end == self._end:
            self._ambiguous = self._end
            return None
        return self._last + 1, self._end

    def accepted(
        self,
        ticket: tuple[int, int],
        now: int,
        mic_samples: int,
        playback_seconds: float,
        progress: asyncio.Task[tuple[int | None, str | None]],
    ) -> None:
        number, speech_end = ticket
        onset = Onset(now, speech_end, mic_samples, playback_seconds, progress)
        item = self._pending.get(number)
        if item is None:
            if number <= self._last:
                progress.cancel()
                return
            if self._orphan:
                self._orphan.progress.cancel()
            self._orphan = onset
        else:
            item.onset = onset
        progress.add_done_callback(lambda _: self._resolve(number))

    def _resolve(self, number: int) -> None:
        item = self._pending.get(number)
        if not item or not item.terminal:
            return
        if item.reason or (item.begun and item.onset and item.onset.progress.done()):
            self._finish(number)

    def _finish(self, number: int, fallback: str | None = None) -> None:
        item = self._pending.pop(number, None)
        if item is None:
            return
        if item.timeout:
            item.timeout.cancel()
        reason = item.reason or ("missing_begin" if not item.begun else fallback)
        end = self._ends.get(item.speech_end)
        onset = item.onset
        rendered = None
        progress_reason = None
        if onset:
            if onset.progress.done() and not onset.progress.cancelled():
                rendered, progress_reason = onset.progress.result()
            else:
                onset.progress.cancel()
                progress_reason = "progress_unavailable"
        if not item.speech_end:
            reason = reason or "unmatched"
        elif end is None:
            reason = reason or "missing_end"
        elif item.speech_end <= self._claimed or item.speech_end == self._ambiguous:
            reason = reason or "ambiguous_audio"
        elif self._cut and end.at <= self._cut:
            reason = reason or "interrupted_tail"
        elif onset is None or onset.speech_end != item.speech_end or onset.at < end.at:
            reason = reason or "ambiguous_audio"
        elif onset.at - end.at > _TTL or time.monotonic_ns() - item.created > _TTL:
            reason = reason or "evicted"
        elif end.reason:
            reason = reason or end.reason
        self._claimed = max(self._claimed, item.speech_end)
        matched = not reason and onset is not None and end is not None
        mark, local_reason = self.positions.between(end.low, end.high) if end else (None, "missing_end")
        local = mark.ns if mark and matched else None
        if local is not None and onset and local > onset.at:
            local, local_reason = None, "clock_mismatch"
        reason = reason or local_reason or progress_reason
        if local is not None and rendered is not None and rendered < local:
            reason = reason or "clock_mismatch"
        estimate = (
            round((rendered - local) / 1e6, 1) if not reason and rendered is not None and local is not None else None
        )
        fields = dict(
            reply=number,
            turn=item.turn,
            speech_end=item.speech_end,
            quality="estimated" if estimate is not None else "unknown",
            reason=reason,
            local_reason=local_reason,
            local_detector=self._mode,
            estimated_response_ms=estimate,
            local_speech_end_to_accept_ms=round((onset.at - local) / 1e6, 1) if onset and local is not None else None,
            speech_end_to_accept_ms=round((onset.at - end.at) / 1e6, 1) if matched and onset and end else None,
            mic_queue_at_speech_end_ms=round(mark.queue / 16, 1) if matched and mark else None,
            mic_queue_ms=round(onset.mic_queue / 16, 1) if matched and onset else None,
            playback_queue_ms=round(onset.playback_queue * 1000, 1) if matched and onset else None,
            source_gap_frames=end.gap if end else None,
            missing_frames=end.missing if end else None,
        )
        self._logger.info("turn_latency", room_tag=self._room_tag, **fields)
        if self.telemetry is not None:
            self.telemetry.turn(fields)

    def close(self) -> None:
        if self._orphan:
            self._orphan.progress.cancel()
            self._orphan = None
        for number in list(self._pending):
            self._finish(number, "session_closed")
