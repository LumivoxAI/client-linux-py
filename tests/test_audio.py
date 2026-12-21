import queue

import numpy as np
import pytest
from lumivox_devicelab import CapturedChunk

from lumivox_client_linux.audio import PCM, _Handler


def test_capture_overflow_discards_queued_audio_and_fails_closed() -> None:
    handler = _Handler()
    handler.chunks = queue.Queue(maxsize=1)
    handler.on_chunk(_chunk(np.array([1], dtype="<i2")))
    handler.on_chunk(_chunk(np.array([2], dtype="<i2")))

    item = handler.chunks.get_nowait()
    assert isinstance(item, RuntimeError)
    handler.on_chunk(_chunk(np.array([3], dtype="<i2")))
    with pytest.raises(queue.Empty):
        handler.chunks.get_nowait()


def _chunk(samples: PCM) -> CapturedChunk:
    return CapturedChunk(
        samples=samples,
        generation=0,
        captured_at_ns=0,
        running_time_ns=0,
        discontinuity=False,
    )
