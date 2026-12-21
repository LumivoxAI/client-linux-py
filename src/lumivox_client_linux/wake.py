"""Local Wakelab VAD and wake-word integration.

The ``[wake]`` TOML table must provide ``classifier_path``, the trusted
``classifier_sha256``, ``model_root``, ``vad`` and ``wake_policy`` tables.
Model artifacts are never downloaded; provision the Silero and openWakeWord
feature files in ``model_root`` before starting the client.

Example table (policy values require calibration for your classifier)::

    [wake]
    classifier_path = "/opt/voice/models/hey-lumi.onnx"
    # Replace with the independently trusted digest for this exact ONNX file.
    classifier_sha256 = "<trusted-lowercase-sha256>"
    model_root = "/var/cache/lumivox/models"
    max_retained_audio_samples = 160000
    [wake.vad]
    speech_threshold = 0.5
    silence_threshold = 0.35
    minimum_speech_samples = 4000
    minimum_silence_samples = 1600
    left_padding_samples = 480
    right_padding_samples = 480
    [wake.wake_policy]
    score_threshold = 0.4
    consecutive_score_count = 3
    silence_bridge_samples = 8000
    pre_roll_samples = 24000

Use ``Wake.from_config(config["wake"])``. Inputs to ``process`` are writable,
mono, one-dimensional little-endian int16 PCM at 16 kHz. Returned PCM chunks
may differ in size from input chunks.
"""

from __future__ import annotations

import hashlib
from typing import Any
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from lumivox_wakelab import (
    InputChunk,
    StreamConfig,
    VadPolicyConfig,
    WakePolicyConfig,
    WakeStreamProcessor,
)
from lumivox_core.logger import get_logger
from lumivox_wakelab.vad import SileroVad, ensure_silero_vad_model
from lumivox_wakelab.wakeword import OpenWakeWord, ensure_openwakeword_feature_models

PCM = NDArray[np.int16]


class Wake:
    """One serialized Wakelab stream with explicitly provisioned local models."""

    def __init__(self, processor: WakeStreamProcessor) -> None:
        self._processor = processor
        self._generation = 0
        self._closed = False

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Wake:
        """Build and warm both backends without permitting model downloads."""
        required = {
            "classifier_path",
            "classifier_sha256",
            "model_root",
            "vad",
            "wake_policy",
            "max_retained_audio_samples",
        }
        missing = required - config.keys()
        if missing:
            raise ValueError(f"missing [wake] settings: {', '.join(sorted(missing))}")

        classifier_path = Path(config["classifier_path"])
        digest = config["classifier_sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("classifier_sha256 must be a lowercase SHA-256 hex digest")
        classifier_bytes = classifier_path.read_bytes()
        if hashlib.sha256(classifier_bytes).hexdigest() != digest:
            raise ValueError("classifier SHA-256 mismatch")

        vad_values = config["vad"]
        wake_values = config["wake_policy"]
        if not isinstance(vad_values, dict) or not isinstance(wake_values, dict):
            raise TypeError("wake.vad and wake.wake_policy must be tables")
        vad_policy = VadPolicyConfig(**vad_values)
        wake_policy = WakePolicyConfig(**wake_values)
        stream_config = StreamConfig(vad_policy, wake_policy, config["max_retained_audio_samples"])
        logger = get_logger(component="client-wake")
        model_root = config["model_root"]
        vad_path = ensure_silero_vad_model(model_root, logger=logger, allow_download=False)
        feature_dir = ensure_openwakeword_feature_models(model_root, logger=logger, allow_download=False)
        vad = SileroVad.load(vad_path, logger=logger)
        wake: OpenWakeWord | None = None
        try:
            wake = OpenWakeWord.load(feature_dir, classifier_path, logger=logger, classifier_bytes=classifier_bytes)
            if vad.active_providers != ("CPUExecutionProvider",) or wake.active_providers != ("CPUExecutionProvider",):
                raise RuntimeError("Wakelab must use CPUExecutionProvider")
            processor = WakeStreamProcessor(stream_config, vad, wake, logger=logger)
        except Exception:
            vad.close()
            if wake is not None:
                wake.close()
            raise
        return cls(processor)

    def process(self, pcm: PCM) -> list[tuple[PCM, bool, bool]]:
        if self._closed:
            raise RuntimeError("Wake is closed")
        chunks = self._processor.process(InputChunk(pcm, 0, 0, self._generation, False))
        return [(chunk.samples, chunk.is_speech, chunk.is_activated) for chunk in chunks]

    def reset(self) -> None:
        """Start a new continuity segment after mute, disconnect, or dropped audio."""
        if self._closed:
            raise RuntimeError("Wake is closed")
        self._processor.discontinue()
        self._processor.rearm()
        self._generation += 1

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._processor.close()
