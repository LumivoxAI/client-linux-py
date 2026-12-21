import queue

import numpy as np
import pytest
from lumivox_devicelab import AudioDevice, CapturedChunk, DeviceSnapshot

from lumivox_client_linux.audio import PCM, CaptureError, choose, _Handler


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
