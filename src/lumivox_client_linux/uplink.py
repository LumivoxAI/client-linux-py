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

    def offer(self, pcm: PCM, speech: bool) -> bool:
        if self.samples + self.silence + pcm.size > self.LIMIT:
            return False
        if not self.live and not speech:
            self.tail.append(pcm)
            self.silence += pcm.size
            # Leading silence carries no command; retain onset context only.
            if not self.samples:
                while self.tail and self.silence - self.tail[0].size >= self.CONTEXT:
                    self.silence -= self.tail.popleft().size
            return True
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
            self._flush(self.CONTEXT)
        pcm = await super().get()
        self.samples -= pcm.size
        self.task_done()
        return pcm
