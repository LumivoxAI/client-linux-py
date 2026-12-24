import queue
import asyncio
import threading
from unittest.mock import Mock

import numpy as np
import pytest
from lumivox_devicelab import (
    AudioDevice,
    CapturedChunk,
    DeviceSnapshot,
    PlaybackTiming,
    PlaybackReceipt,
    PlaybackSubmissionError,
)

from lumivox_client_linux.audio import PCM, Audio, CaptureError, choose, _Handler
from lumivox_client_linux.config import Settings


@pytest.mark.asyncio
async def test_lost_aec_without_another_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    route = Mock()
    route.status.ready = True
    monkeypatch.setattr("lumivox_client_linux.audio.EchoCancelMicrophone", Mock(return_value=route))
    monkeypatch.setattr("lumivox_client_linux.audio.MicrophoneCapturePipeline", Mock())
    monkeypatch.setattr("lumivox_client_linux.audio.SpeakerPlaybackPipeline", Mock())
    audio = Audio(Mock(), Settings(microphone="mic", speaker="sink", aec=True))
    await audio.start()
    try:
        pending = asyncio.create_task(audio.read())
        await asyncio.sleep(0)
        route.status.ready = False
        with pytest.raises(CaptureError, match="AEC route lost"):
            await asyncio.wait_for(pending, 2)
    finally:
        await audio.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [True, False])
async def test_interrupt_blocked_submit_never_replays_old_audio(monkeypatch: pytest.MonkeyPatch, partial: bool) -> None:
    entered = threading.Event()
    stopped = threading.Event()
    first, second = Mock(), Mock()
    submitted: list[bytes] = []

    def block(pcm: PCM) -> None:
        submitted.append(pcm.tobytes())
        entered.set()
        assert stopped.wait(3), "immediate stop did not release submit"
        if partial:
            raise PlaybackSubmissionError("interrupted", accepted_frames=1)

    def stop(*, immediate: bool) -> None:
        assert immediate
        stopped.set()

    def accept(pcm: PCM) -> PlaybackReceipt:
        submitted.append(pcm.tobytes())
        return PlaybackReceipt(1, 0, pcm.size)

    first.submit_tracked.side_effect = block
    first.stop.side_effect = stop
    second.submit_tracked.side_effect = accept
    monkeypatch.setattr("lumivox_client_linux.audio.SpeakerPlaybackPipeline", Mock(side_effect=[first, second]))
    audio = Audio(Mock(), Settings(speaker="sink"))
    await audio.start()
    old = np.array([10, 20], dtype="<i2")
    new = np.array([30, 40], dtype="<i2")
    try:
        pending = asyncio.create_task(audio.play(old))
        assert await asyncio.to_thread(entered.wait, 2)
        await asyncio.wait_for(audio.silence(), 2)
        assert not await asyncio.wait_for(pending, 2)
        assert not audio.playing()
        receipt = await audio.play(new)
        assert receipt is not None
        second.timing.side_effect = [PlaybackTiming(1, 2, 2, n, n * 100, None, 0, 0) for n in (1, 2)]
        assert await audio.progress(receipt, 1) == (200, None)
        assert submitted == [old.tobytes(), new.tobytes()]
    finally:
        stopped.set()
        await audio.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", [True, False])
async def test_speaker_restart_or_gap_never_confirms_old_onset(gap: bool) -> None:
    audio = Audio(Mock(), Settings(speaker="sink"))
    original = Mock()
    original.timing.return_value = PlaybackTiming(1, 2, 2, 2, 100, None, 0, int(gap))
    audio._speaker = original
    progress = audio.progress(PlaybackReceipt(1, 0, 2), 0)
    if not gap:
        audio._speaker = Mock()
    assert await progress == (None, "playback_gap" if gap else "interrupted")


def test_capture_overflow_discards_queued_audio_and_fails_closed() -> None:
    handler = _Handler()
    handler.chunks = queue.Queue(maxsize=1)
    handler.on_chunk(_chunk(np.array([1], dtype="<i2")))
    handler.on_chunk(_chunk(np.array([2], dtype="<i2")))

    item = handler.chunks.get_nowait()
    assert isinstance(item, CaptureError) and "queue overflow" in str(item)
    handler.on_chunk(_chunk(np.array([3], dtype="<i2")))
    with pytest.raises(queue.Empty):
        handler.chunks.get_nowait()


def test_device_choice_preserves_preference_and_respects_fallback() -> None:
    preferred = AudioDevice("preferred", "A", False, ())
    fallback = AudioDevice("fallback", "B", True, ())
    snapshot = DeviceSnapshot((fallback, preferred), fallback)
    assert choose(snapshot, "preferred", True) == "preferred"
    assert choose(snapshot, "missing", False) == ""
    assert choose(snapshot, "missing", True) == "fallback"
    assert choose(snapshot, "", True) == "fallback"


def test_empty_preference_uses_default_or_only_available_device() -> None:
    only = AudioDevice("only", "A", False, ())
    other = AudioDevice("other", "B", False, ())
    assert choose(DeviceSnapshot((only,), None), "", False) == "only"
    assert choose(DeviceSnapshot((only, other), None), "", True) == ""
    assert choose(DeviceSnapshot((), None), "missing", True) == ""


def _chunk(samples: PCM) -> CapturedChunk:
    return CapturedChunk(
        samples=samples,
        generation=0,
        captured_at_ns=0,
        running_time_ns=0,
        discontinuity=False,
    )
