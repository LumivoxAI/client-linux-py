"""Provision, validate and warm local VAD and wake models before opening audio."""

from __future__ import annotations

import shutil
import hashlib
from typing import Any
from pathlib import Path
from tempfile import NamedTemporaryFile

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

from .config import MODEL_ROOT

PCM = NDArray[np.int16]


def _seed(root: Path) -> None:
    # The shared workstation already carries these assets in a legacy layout.
    # Never modify those files. WakeLab checks the copies against its own manifests.
    sources = {
        "silero_vad/V6_2_1/silero_vad.onnx": "silero-vad/v6.2.1/silero_vad.onnx",
        "oww/lib/melspectrogram.onnx": "openwakeword-features/v0.5.1/melspectrogram.onnx",
        "oww/lib/embedding_model.onnx": "openwakeword-features/v0.5.1/embedding_model.onnx",
    }
    for source, target in sources.items():
        src, dst = MODEL_ROOT / source, root / target
        if not dst.exists() and src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=dst.parent) as temp:
                with src.open("rb") as file:
                    shutil.copyfileobj(file, temp)
                temp.flush()
                try:
                    dst.hardlink_to(temp.name)
                except FileExistsError:
                    pass  # Another installation populated the same cache.


class Wake:
    """One serialized Wakelab stream with explicitly provisioned local models."""

    def __init__(self, processor: WakeStreamProcessor) -> None:
        self._processor = processor
        self._generation = 0
        self._closed = False

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Wake:
        """Load a trusted local classifier; provision shared dependencies on cache miss."""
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
        model_root = Path(config["model_root"])
        _seed(model_root)
        vad_path = ensure_silero_vad_model(model_root, logger=logger, allow_download=True)
        feature_dir = ensure_openwakeword_feature_models(model_root, logger=logger, allow_download=True)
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
