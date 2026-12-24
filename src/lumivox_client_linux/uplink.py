"""Preserve commands across cold admission and catch up during open silence."""

import asyncio
from collections import deque

from .rtc import PCM


class Uplink(asyncio.Queue[PCM]):
    LIMIT = 25 * 16000
    CONTEXT = 6400
    # Preserve the agent's 1.2 s endpoint window, including recent onset context.
    _ONSET = 1280
    _SEPARATOR = 19200

    def __init__(self, *, wake: bool = False) -> None:
        super().__init__(maxsize=self.LIMIT)
        self._wake = wake
        self.live = False
        self.samples = 0
        self.tail: deque[tuple[PCM, int]] = deque()
        self._queued: deque[tuple[int, int]] = deque()
        self._cursor = 0
        self.dequeued = 0
        self.silence = 0
        self.truncated = False
        self._gap_left = self._SEPARATOR

    def _enqueue(self, pcm: PCM, start: int) -> None:
        self.put_nowait(pcm)
        self.samples += pcm.size
        end = start + pcm.size
        if self._queued and self._queued[-1][1] == start:
            start = self._queued.pop()[0]
        self._queued.append((start, end))

    def offer(self, pcm: PCM, speech: bool, *, end: int | None = None) -> bool:
        self._cursor = self._cursor + pcm.size if end is None else end
        start = self._cursor - pcm.size
        if self.samples + self.silence + pcm.size > self.LIMIT and (speech or self.live or self.samples):
            if speech:
                return False
            # A full command must survive the first live silence, even if the
            # sender has freed less space than the next capture block needs.
            self.truncated = True
        if self.live and not self.samples and not speech and pcm.size <= self.LIMIT:
            self._gap_left = max(0, self._gap_left - pcm.size)
            self._enqueue(pcm, start)
            return True
        if not speech:
            self.tail.append((pcm, start))
            self.silence += pcm.size
            if self.live or self.truncated:
                self._advance_gap()
            elif not self.samples:
                self._keep_recent(self.CONTEXT)
            return True
        if self.truncated and (not self.live or self._gap_left > self.silence):
            return False
        self.truncated = False
        self._flush(self.silence)
        self._gap_left = self._SEPARATOR
        self._enqueue(pcm, start)
        return True

    def _keep_recent(self, limit: int) -> None:
        while self.silence > limit:
            part, start = self.tail.popleft()
            skip = min(part.size, self.silence - limit)
            if skip < part.size:
                self.tail.appendleft((part[skip:], start + skip))
            self.silence -= skip

    def _flush(self, limit: int) -> None:
        self._gap_left = max(0, self._gap_left - limit)
        while limit:
            part, start = self.tail.popleft()
            if part.size > limit:
                self.tail.appendleft((part[limit:], start + limit))
                part = part[:limit]
            self._enqueue(part, start)
            self.silence -= part.size
            limit -= part.size

    def _advance_gap(self) -> None:
        # Only the still-open silence behind queued audio can shrink.
        prefix = self._gap_left if self._wake else max(0, self._gap_left - self._ONSET)
        self._flush(min(self.silence, prefix, self.LIMIT - self.samples))
        self._keep_recent(min(self._ONSET, self.LIMIT - self.samples))

    async def get(self) -> PCM:
        if not self.live:
            self.live = True
            if self.samples:
                self._advance_gap()
            else:
                self._flush(self.silence)
        pcm = await super().get()
        start, end = self._queued.popleft()
        self.dequeued = start + pcm.size
        if self.dequeued < end:
            self._queued.appendleft((self.dequeued, end))
        self.samples -= pcm.size
        if not self.samples and self.silence:
            if self._wake and not self._gap_left:
                # A full separator is already committed. Keeping another rolling
                # tail here would pin its latency in front of every raw frame.
                # Only classified idle audio is in tail; WakeBuffer owns the rest.
                self.tail.clear()
                self.silence = 0
            else:
                self._flush(self.silence)
        self.task_done()
        return pcm


class WakeBuffer:
    """Align raw capture with differently chunked, delayed WakeLab output."""

    def __init__(self) -> None:
        self._pending: deque[PCM] = deque()
        self._forwarded = 0
        self._direct = False
        self.undecided = 0

    @property
    def waiting(self) -> int:
        return self.undecided - self._forwarded

    def discard_idle(self) -> None:
        # A manual start has no wake pre-roll. Skip decisions for pre-start PCM.
        self._pending.clear()
        self._forwarded = self.undecided

    def capture(self, source: Uplink, pcm: PCM, end: int) -> bool:
        self.undecided += pcm.size
        # When caught up, send even the undecided suffix ahead of inference.
        # If the sender stalls, return to classified catch-up rather than
        # accumulating latency forever. Never trim unclassified samples.
        if source.live and not source.samples and not source.truncated:
            self._direct = True
        elif source.samples > 1280:  # 80 ms, above normal VAD padding plus one frame.
            self._direct = False
        if not self._direct:
            self._pending.append(pcm)
            return True
        cursor = end - self.waiting
        while self._pending:
            part = self._pending.popleft()
            cursor += part.size
            if not source.offer(part, True, end=cursor):
                return False
        self._forwarded = self.undecided
        return source.offer(pcm, True, end=end)

    def classified(self, chunk: PCM) -> PCM | None:
        """Return only samples not yet sent; all decisions still drive VAD policy."""
        self.undecided -= chunk.size
        if self._forwarded >= chunk.size:
            self._forwarded -= chunk.size
            return None
        if self._forwarded:
            chunk = chunk[self._forwarded :]
            self._forwarded = 0
        remaining = chunk.size
        while remaining:
            part = self._pending.popleft()
            if remaining < part.size:
                self._pending.appendleft(part[remaining:])
                break
            remaining -= part.size
        return chunk
