"""One opt-in grant, one bounded best-effort writer on the existing control socket."""

import asyncio
from typing import Any
from collections import deque

import aiohttp

_REASONS = frozenset(
    """missing_start speech_gap interrupted evicted reply_gap overlap missing_terminal reordered
    conflict missing_audio cancelled missing_begin missing_end ambiguous_audio interrupted_tail clock_mismatch
    progress_unavailable timing_unavailable playback_gap no_source_span no_source_time discontinuity pending_decision
    protected_only no_speech_decision ambiguous not_forwarded session_closed""".split()
)
_MEASUREMENTS = (
    "local_speech_end_to_accept_ms",
    "speech_end_to_accept_ms",
    "mic_queue_at_speech_end_ms",
    "mic_queue_ms",
    "playback_queue_ms",
    "source_gap_frames",
    "missing_frames",
)


def _measurement(value: float | None) -> int | None:
    return round(value) if value is not None and 0 <= value <= 600_000 else None


class Telemetry:
    def __init__(
        self, ws: aiohttp.ClientWebSocketResponse, request: str, requested: float, granted: float, drops: int
    ) -> None:
        self._ws = ws
        self._request = request
        self._granted = granted
        self._grant_ms = _measurement((granted - requested) * 1000)
        self._connect_ms: int | None = None
        self._reported = False
        self._drops = drops
        self._pending: deque[dict[str, Any]] = deque()
        self._writer: asyncio.Task[None] | None = None

    def connected(self, seconds: float) -> None:
        self._connect_ms = _measurement(seconds * 1000)

    def activation(self, admitted: float | None) -> None:
        if self._reported:
            return
        self._reported = True
        self._enqueue(
            type="activation_latency",
            outcome="admitted" if admitted is not None else "not_admitted",
            request_to_grant_ms=self._grant_ms,
            grant_to_admit_ms=_measurement((admitted - self._granted) * 1000) if admitted is not None else None,
            rtc_connect_ms=self._connect_ms,
        )

    def turn(self, fields: dict[str, Any]) -> None:
        keys = fields["reply"], fields["turn"], fields["speech_end"]
        if min(keys) <= 0:
            return
        if max(keys) >= 2**31:
            self._drop()
            return
        estimate = _measurement(fields["estimated_response_ms"])
        reason = fields["reason"]
        self._enqueue(
            type="latency",
            reply=keys[0],
            turn=keys[1],
            speech_end=keys[2],
            local_detector=fields["local_detector"],
            quality="estimated" if estimate is not None else "unknown",
            reason="ok" if estimate is not None else reason if reason in _REASONS else "other",
            estimated_response_ms=estimate,
            **{name: _measurement(fields[name]) for name in _MEASUREMENTS},
        )

    def _drop(self, count: int = 1) -> None:
        self._drops = min(2**31 - 1, self._drops + count)

    def _enqueue(self, **fields: Any) -> None:
        # Keep the in-flight head in the bound until send_json completes.
        if len(self._pending) >= 16:
            self._drop()
            return
        fields.update(id=self._request, drops=self._drops)
        self._pending.append(fields)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._send())

    async def _send(self) -> None:
        while self._pending:
            try:
                async with asyncio.timeout(0.25):
                    await self._ws.send_json(self._pending[0])
            except (aiohttp.ClientError, OSError):
                self._drop()
            self._pending.popleft()

    async def close(self, *, disconnected: bool) -> int:
        self.activation(None)
        writer = self._writer
        if writer is not None:
            try:
                if not disconnected:
                    await asyncio.wait((writer,), timeout=0.05)
            finally:
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)
                self._drop(len(self._pending))
                self._pending.clear()
        return self._drops
