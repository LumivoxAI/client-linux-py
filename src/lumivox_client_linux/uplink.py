"""Preserve commands across cold admission without streaming the entire idle wait."""

import asyncio
from collections import deque

from .rtc import PCM


class Uplink(asyncio.Queue[PCM]):
    LIMIT = 25 * 16000
    CONTEXT = 6400

    def __init__(self) -> None:
        super().__init__(maxsize=self.LIMIT)
        self.live = False
        self.samples = 0
        self.tail: deque[PCM] = deque()
        self.silence = 0
        self.truncated = False

    def offer(self, pcm: PCM, speech: bool) -> bool:
        if not self.live and not speech:
            # Waiting for a cold worker must not evict the command. Once a gap no
            # longer fits, it can only be trailing silence, never an internal pause.
            if self.truncated:
                return True
            if self.samples + self.silence + pcm.size > self.LIMIT:
                if self.samples:
                    self.truncated = True
                    return True
                self.tail.clear()
                pcm = pcm[-self.CONTEXT :]
                self.silence = 0
            self.tail.append(pcm)
            self.silence += pcm.size
            # Leading silence carries no command; retain onset context only.
            if not self.samples:
                while self.tail and self.silence - self.tail[0].size >= self.CONTEXT:
                    self.silence -= self.tail.popleft().size
            return True
        if self.truncated or self.samples + self.silence + pcm.size > self.LIMIT:
            return False
        self._flush(self.silence)
        self.put_nowait(pcm)
        self.samples += pcm.size
        return True

    def _flush(self, limit: int) -> None:
        while self.tail and limit:
            part = self.tail.popleft()[:limit]
            self.put_nowait(part)
            self.samples += part.size
            limit -= part.size
        self.tail.clear()
        self.silence = 0

    async def get(self) -> PCM:
        if not self.live:
            self.live = True
            self.truncated = False
            self._flush(self.CONTEXT if self.samples else 0)
        pcm = await super().get()
        self.samples -= pcm.size
        self.task_done()
        return pcm
