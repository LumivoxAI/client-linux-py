import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import aiohttp
from lumivox_devicelab import SourceSpan
from lumivox_core.logger import Logger

from lumivox_client_linux import latency
from lumivox_client_linux.uplink import Uplink
from lumivox_client_linux.latency import TurnLatency
from lumivox_client_linux.positions import Positions
from lumivox_client_linux.telemetry import Telemetry


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    now = [10_000_000_000]
    monkeypatch.setattr(latency, "time", SimpleNamespace(monotonic_ns=lambda: now[0]))
    return now


def speech(timing: TurnLatency, n: int, now: int) -> None:
    p = timing.positions
    p.capture(320, 1, SourceSpan(1, 1, p.total * 3, 960, 48000, now - 100_000_000, None, 0, 0), False)
    p.local(p.total - 160, 160, True, True, 800, 15)
    p.local(p.total, 160, False, False, 960, 0)
    p.sent(p.total, 320)
    assert timing.remote(True, n)
    assert not timing.remote(True, n)
    assert timing.remote(False, n)
    assert not timing.remote(False, n)


async def audio(timing: TurnLatency, now: int, reason: str | None = None) -> None:
    ticket = timing.starts_audio(now + 200_000_000)
    assert ticket

    async def render() -> tuple[int | None, str | None]:
        return (None, reason) if reason else (now + 250_000_000, None)

    task = asyncio.create_task(render())
    timing.accepted(ticket, now + 200_000_000, 160, 0.05, task)
    await task


@pytest.mark.asyncio
async def test_telemetry_send_failure_and_measurements(clock: list[int]) -> None:
    ws = Mock(spec=aiohttp.ClientWebSocketResponse)
    ws.send_json.side_effect = [ConnectionResetError(), None, None]
    timing = TurnLatency(Mock(spec=Logger), wake=True)
    reports = Telemetry(ws, "123e4567-e89b-42d3-a456-426614174000", 1, 2, 0)
    timing.telemetry = reports
    reports.activation(3)
    await asyncio.sleep(0)
    for number, reason in enumerate((None, "private error"), 1):
        speech(timing, number, clock[0])
        timing.reply("begin", number, 0, 0)
        await audio(timing, clock[0], reason)
        timing.reply("done", number, number, number)
        clock[0] += 1_000_000_000
    timing.close()
    assert await reports.close(disconnected=False) == 1
    _, estimated, unknown = [call.args[0] for call in ws.send_json.await_args_list]
    assert estimated == dict(
        type="latency",
        id="123e4567-e89b-42d3-a456-426614174000",
        drops=1,
        reply=1,
        turn=1,
        speech_end=1,
        local_detector="wake_vad",
        quality="estimated",
        reason="ok",
        estimated_response_ms=341,
        local_speech_end_to_accept_ms=291,
        speech_end_to_accept_ms=200,
        mic_queue_at_speech_end_ms=50,
        mic_queue_ms=10,
        playback_queue_ms=50,
        source_gap_frames=None,
        missing_frames=None,
    )
    assert unknown["reason"] == "other" and unknown["estimated_response_ms"] is None


@pytest.mark.asyncio
async def test_late_begin_late_terminal_and_repeated_short_audio(clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    timing.room("lumivox-123e4567-e89b-42d3-a456-426614174000")
    speech(timing, 1, clock[0])
    await audio(timing, clock[0])
    timing.reply("begin", 1, 0, 0)
    clock[0] += 1_000_000_000
    speech(timing, 2, clock[0])
    timing.reply("done", 1, 7, 1)
    timing.reply("done", 1, 7, 1)
    timing.reply("begin", 2, 0, 0)
    timing.reply("done", 2, 9, 2)
    await audio(timing, clock[0])
    assert log.info.call_count == 2
    for n, call in enumerate(log.info.call_args_list, 1):
        fields = call.kwargs
        assert fields["room_tag"] == "14174000"
        assert fields["reply"] == fields["speech_end"] == n
        assert fields["turn"] == 5 + 2 * n
        assert fields["estimated_response_ms"] == 341
        assert fields["local_speech_end_to_accept_ms"] == 291
        assert fields["speech_end_to_accept_ms"] == 200
        assert fields["quality"] == "estimated"
        assert "response_ms" not in fields
    timing.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "missing_start",
        "speech_gap",
        "reply_gap",
        "reordered",
        "unmatched",
        "cancelled",
        "playback_gap",
        "overlap",
        "interrupted",
    ],
)
async def test_no_guess_on_incomplete_evidence(case: str, clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    n = 2 if case == "speech_gap" else 1
    r = 2 if case in ("reply_gap", "overlap") else 1
    if case == "missing_start":
        assert not timing.remote(False, n)
        assert not timing.remote(True, n)
    else:
        speech(timing, n, clock[0])
    if case == "overlap":
        timing.reply("begin", 1, 0, 0)
    if case == "reordered":
        timing.reply("done", r, 1, n)
    timing.reply("begin", r, 0, 0)
    if case == "interrupted":
        timing.interrupt()
    if case == "reordered":
        assert timing.starts_audio(clock[0]) is None
    else:
        await audio(timing, clock[0], case if case == "playback_gap" else None)
    timing.reply(
        "cancel" if case == "cancelled" else "done", r, 0 if case == "unmatched" else 1, 0 if case == "unmatched" else n
    )
    fields = log.info.call_args.kwargs
    assert fields["quality"] == "unknown" and fields["estimated_response_ms"] is None
    assert fields["reason"] == case
    timing.close()


@pytest.mark.asyncio
async def test_cancelled_submit_cannot_consume_next_turn(clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    speech(timing, 1, clock[0])
    timing.reply("begin", 1, 0, 0)
    ticket = timing.starts_audio(clock[0])
    assert ticket
    timing.reply("cancel", 1, 2, 1)
    clock[0] += 1_000_000_000
    speech(timing, 2, clock[0])
    timing.reply("begin", 2, 0, 0)
    old: asyncio.Task[tuple[int | None, str | None]] = asyncio.create_task(asyncio.sleep(0, result=(1, None)))
    timing.accepted(ticket, clock[0], 0, 0, old)
    await audio(timing, clock[0])
    timing.reply("done", 2, 3, 2)
    assert old.cancelled()
    assert [c.kwargs["estimated_response_ms"] for c in log.info.call_args_list] == [None, 341]
    timing.close()


@pytest.mark.asyncio
async def test_lost_terminal_and_evicted_history(clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    for number in range(1, 67):
        timing.reply("begin", number, 0, 0)
    assert log.info.call_count == 2
    timing.reply("done", 1, 1, 1)
    timing.close()
    assert log.info.call_count == 66
    assert all(c.kwargs["quality"] == "unknown" for c in log.info.call_args_list)


@pytest.mark.parametrize(
    "case",
    [
        "epoch",
        "generation",
        "gap",
        "discontinuity",
        "no_source_span",
        "no_source_time",
        "protected_only",
        "not_forwarded",
        "pending_decision",
        "ambiguous",
    ],
)
def test_source_breaks_and_missing_marks(case: str) -> None:
    p = Positions()
    p.capture(160, 1, SourceSpan(1, 1, 0, 480, 48000, 1, None, 0, 0), False)
    span = SourceSpan(
        1,
        2 if case == "epoch" else 1,
        500 if case == "gap" else 480,
        480,
        48000,
        None if case == "no_source_time" else 10_000_001,
        4 if case == "gap" else None,
        0,
        0,
    )
    if case == "no_source_span":
        p = Positions()
    p.capture(
        160, 2 if case == "generation" else 1, None if case == "no_source_span" else span, case == "discontinuity"
    )
    if case == "ambiguous":
        p.local(80, 80, True, True, 0, 0)
        p.local(160, 80, False, False, 0, 0)
    p.local(p.total - 80, 80, case != "protected_only", True, 0, 0)
    if case != "pending_decision":
        p.local(p.total, 80, False, False, 0, 0)
    p.sent(p.total, 40 if case == "not_forwarded" else 160)
    _, reason = p.between(0, p.total)
    assert reason == ("discontinuity" if case in ("epoch", "generation", "gap") else case)
    if case == "gap":
        assert (p.gap_frames, p.missing_frames) == (20, 4)


@pytest.mark.asyncio
async def test_missing_begin_does_not_consume_next_audio(clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    speech(timing, 1, clock[0])
    timing.reply("done", 1, 2, 1)
    clock[0] += 1_000_000_000
    speech(timing, 2, clock[0])
    timing.reply("begin", 2, 0, 0)
    await audio(timing, clock[0])
    timing.reply("done", 2, 3, 2)
    timing.close()
    assert log.info.call_count == 2
    assert all(c.kwargs["estimated_response_ms"] is None for c in log.info.call_args_list)


@pytest.mark.asyncio
async def test_late_decision_after_raw_send_uses_source_not_callback(clock: list[int]) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log, wake=True)
    p = timing.positions
    p.capture(160, 1, SourceSpan(1, 1, 0, 480, 48000, clock[0] - 100_000_000, None, 0, 0), False)
    p.sent(160, 160)
    timing.remote(True, 1)
    timing.remote(False, 1)
    timing.reply("begin", 1, 0, 0)
    await audio(timing, clock[0])
    p.local(100, 100, True, True, 0, 19)
    p.local(160, 60, False, False, 0, 0)
    timing.reply("done", 1, 4, 1)
    assert log.info.call_args.kwargs["estimated_response_ms"] == 345
    timing.close()


@pytest.mark.parametrize("gap,separate", [(80, False), (5119, False), (5120, False), (80, True)])
def test_level_bridges_only_short_pauses_inside_one_boundary(gap: int, separate: bool) -> None:
    p = Positions(level=True)
    size = 480 + gap
    p.capture(size, 1, SourceSpan(1, 1, 0, size, 16000, 0, None, 0, 0), False)
    p.local(160, 160, True, True, 0, 0)
    p.local(160 + gap, gap, False, False, 0, 0)
    p.sent(160 + gap, 160 + gap)
    if separate:
        p.seal()
    p.local(320 + gap, 160, True, True, 0, 0)
    p.local(size, 160, False, False, 0, 0)
    p.sent(size, 320)
    mark, reason = p.between(160 + gap if separate else 0, size)
    if gap >= 5120:
        assert reason == "ambiguous" and mark is None
    else:
        assert mark and mark.ns == (319 + gap) * 62500
        if separate:
            first, _ = p.between(0, 160 + gap)
            assert first and first.ns == 159 * 62500


@pytest.mark.asyncio
async def test_trimmed_silence_preserves_original_offsets() -> None:
    source = Uplink()
    pcm = np.zeros(40000, dtype=np.int16)
    source.offer(pcm[:160], True, end=960)
    source.offer(pcm[:160], True, end=1120)
    await source.get()
    source.offer(pcm, False, end=41120)
    source.offer(pcm[:160], True, end=41280)
    ranges = []
    while not source.empty():
        block = await source.get()
        ranges.append((source.dequeued - block.size, source.dequeued))
    assert ranges == [(960, 1120), (1120, 19040), (39840, 41120), (41120, 41280)]
