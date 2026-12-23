from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from lumivox_core.logger import Logger

from lumivox_client_linux import latency
from lumivox_client_linux.latency import TurnLatency


def test_cold_local_end_before_remote_start_and_late_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    timing.room("lumivox-123e4567-e89b-42d3-a456-426614174000")
    timing.local(True, 10.0, 800)
    timing.local(False, 10.2, 960)
    monkeypatch.setattr(latency, "time", SimpleNamespace(monotonic=lambda: 10.25))
    timing.remote(True)
    timing.accepted(10.21, 0, 0)
    log.info.assert_not_called()
    timing.remote(False)
    timing.accepted(10.375, 160, 0.05)
    timing.local(True, 10.1, 0)
    timing.local(False, 10.5, 0)
    timing.accepted(10.6, 0, 0)
    log.info.assert_called_once_with(
        "turn_latency",
        room_tag="14174000",
        speech_end=1,
        local_speech_end_to_accept_ms=375.0,
        speech_end_to_accept_ms=125.0,
        mic_queue_ms=10.0,
        mic_queue_at_speech_end_ms=50.0,
        playback_queue_ms=50.0,
    )


def test_count_unmatched_ends_but_never_reuse_superseded_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    timing.room("private-room-name")
    monkeypatch.setattr(latency, "time", SimpleNamespace(monotonic=lambda: 20.0))
    timing.remote(False)
    timing.local(False, 10.0, 0)
    timing.accepted(11.0, 0, 0)
    log.info.assert_not_called()
    timing.remote(True)
    timing.local(True, 12.0, 160)
    timing.local(False, 13.0, 0)
    timing.remote(False)
    timing.remote(True)
    timing.accepted(20.01, 0, 0)
    log.info.assert_not_called()
    timing.remote(False)
    timing.accepted(20.025, 0, 0)
    fields = log.info.call_args.kwargs
    assert fields["room_tag"] is None
    assert fields["speech_end"] == 3
    assert fields["local_speech_end_to_accept_ms"] is None
    assert fields["mic_queue_at_speech_end_ms"] is None
    assert fields["speech_end_to_accept_ms"] == 25.0


def test_local_speech_blocks_previous_reply_and_discontinuity_discards_evidence() -> None:
    log = Mock(spec=Logger)
    timing = TurnLatency(log)
    timing.local(True, 10.0, 0)
    timing.local(False, 10.1, 0)
    timing.local(True, 10.2, 0)
    timing.accepted(11.0, 0, 0)
    timing.local(False, 11.1, 0)
    timing.discontinue()
    timing.accepted(11.2, 0, 0)
    log.info.assert_not_called()
