"""Join delayed classifications and successful uplink writes in capture sample coordinates."""

from collections import deque
from dataclasses import dataclass

from lumivox_devicelab import SourceSpan


@dataclass(slots=True)
class Mark:
    start: int
    sample: int
    ns: int | None
    queue: int
    reason: str | None


class Positions:
    def __init__(self, *, level: bool = False) -> None:
        self._level = level
        self._floor = 0
        self.total = 0
        self.forwarded = 0
        self._generation: int | None = None
        self._spans: deque[tuple[int, int, SourceSpan | None]] = deque(maxlen=8192)
        self._sent: deque[tuple[int, int]] = deque(maxlen=256)
        self._marks: deque[Mark] = deque(maxlen=64)
        self._active = False
        self._classified = 0
        self._protected = 0
        self._boundaries: deque[int] = deque(maxlen=64)
        self._lost = -1
        self.gap_frames: int | None = None
        self.missing_frames: int | None = None

    def capture(self, size: int, generation: int | None, span: SourceSpan | None, discontinuity: bool) -> None:
        previous = self._spans[-1][2] if self._spans else None
        boundary = discontinuity or generation != self._generation
        if previous is not None and span is not None and generation == self._generation:
            if (previous.domain, previous.epoch, previous.rate) != (span.domain, span.epoch, span.rate):
                boundary = True
            else:
                gap = span.start_frame - (previous.start_frame + previous.frames)
                if gap or span.missing_frames:
                    boundary = True
                    self.gap_frames = gap
                    self.missing_frames = span.missing_frames
        elif self._spans and (span is None) != (previous is None):
            boundary = True
        if boundary and self._spans:
            if len(self._boundaries) == self._boundaries.maxlen:
                self._lost = max(self._lost, self._boundaries[0])
            self._boundaries.append(self.total)
            self._floor = self.total
            self._active = False
        self._generation = generation
        self._spans.append((self.total, self.total + size, span))
        self.total += size

    def seal(self) -> None:
        self._floor = self.forwarded

    def sent(self, end: int, size: int) -> None:
        start = end - size
        if self._sent and self._sent[-1][1] == start:
            start = self._sent.pop()[0]
        self._sent.append((start, end))
        self.forwarded = end

    def _anchor(self, sample: int) -> tuple[int | None, str | None]:
        for start, end, span in reversed(self._spans):
            if start <= sample < end:
                if span is None or not span.frames:
                    return None, "no_source_span"
                if span.monotonic_ns is None:
                    return None, "no_source_time"
                # Preserve the individual SRC block's endpoints, including fractional-rate rounding.
                offset = (sample - start) * span.frames // (end - start)
                return span.monotonic_ns + offset * 1_000_000_000 // span.rate, None
        return None, "evicted"

    def local(self, end: int, size: int, speech: bool, protected: bool, queue: int, trailing: int) -> None:
        self._classified = end
        if not speech:
            if protected:
                self._protected = end
            self._active = False
            return
        # A level threshold splits individual words. Bridge only within the current server
        # window and strictly below its 320 ms silence boundary. Never extend the endpoint.
        if self._level and not self._active and self._marks:
            last = self._marks[-1]
            self._active = last.start >= self._floor and end - size - last.sample - 1 < 5120
        if not self._active:
            if len(self._marks) == self._marks.maxlen:
                self._lost = max(self._lost, self._marks[0].sample)
            self._marks.append(Mark(end - size, end - 1, None, queue, "no_signal"))
            self._active = True
        if trailing < size:
            mark = self._marks[-1]
            mark.sample = end - trailing - 1
            mark.queue = queue
            mark.ns, mark.reason = self._anchor(mark.sample)

    def between(self, low: int, high: int) -> tuple[Mark | None, str | None]:
        if low <= self._lost:
            return None, "evicted"
        if any(low <= boundary < high for boundary in self._boundaries):
            return None, "discontinuity"
        candidates = [m for m in self._marks if low <= m.sample < high]
        if not candidates:
            if self._classified < high:
                return None, "pending_decision"
            if low < self._protected <= high:
                return None, "protected_only"
            return None, "no_speech_decision"
        mark = candidates[0]
        if len(candidates) != 1 or mark.start < low:
            return None, "ambiguous"
        if self._active and mark is self._marks[-1]:
            return None, "pending_decision"
        if not any(start <= mark.sample < end for start, end in reversed(self._sent)):
            return None, "not_forwarded"
        return mark, mark.reason
