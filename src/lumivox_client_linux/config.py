"""One editable installation document. Pairing secrets live separately."""

from __future__ import annotations

import os
import json
import socket
from uuid import UUID, uuid4
from typing import Any
from pathlib import Path
from tempfile import NamedTemporaryFile
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import tomlkit

MODEL_ROOT = Path("/home/rean/projects/lumivox_ai/data/model")


def _marina() -> dict[str, Any]:
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return {
        "classifier_path": str(MODEL_ROOT / "oww/marina/v2/marina_dnn_ex1000_64.onnx"),
        "classifier_sha256": "277fe873654cdf40f8c8bc8a033fa941cc6fecad6d7edb805f416f0027287384",
        "model_root": str(cache / "lumivox/models"),
        "max_retained_audio_samples": 160000,
        "vad": {
            "speech_threshold": 0.5,
            "silence_threshold": 0.35,
            "minimum_speech_samples": 4000,
            "minimum_silence_samples": 1600,
            "left_padding_samples": 480,
            "right_padding_samples": 480,
        },
        "wake_policy": {
            "score_threshold": 0.4,
            "consecutive_score_count": 3,
            "silence_bridge_samples": 8000,
            "pre_roll_samples": 24000,
        },
    }


def endpoint(value: str) -> str:
    if not isinstance(value, str) or not value.startswith(("ws://", "wss://")):
        raise ValueError("Invalid endpoint")
    url = urlsplit(value)
    local = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if not url.hostname or url.username is not None or url.query or url.fragment or url.port == 0:
        raise ValueError("Invalid endpoint")
    if url.scheme != "wss" and not (local and url.scheme == "ws"):
        raise ValueError("Use wss outside loopback")
    return value.rstrip("/")


def identifier(value: str) -> str:
    if not isinstance(value, str) or str(UUID(value, version=4)) != value:
        raise ValueError("Expected canonical UUIDv4")
    return value


@dataclass(frozen=True)
class Settings:
    microphone: str = ""
    speaker: str = ""
    muted: bool = False
    volume: float = 1.0
    aec: bool = True
    microphone_fallback: bool = True
    speaker_fallback: bool = True

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) for v in (self.microphone, self.speaker)):
            raise ValueError("Expected microphone and speaker IDs")
        if type(self.volume) not in (int, float) or not 0 <= self.volume <= 1:
            raise ValueError("Invalid volume")
        if not all(
            isinstance(v, bool) for v in (self.aec, self.muted, self.microphone_fallback, self.speaker_fallback)
        ):
            raise ValueError("Expected boolean flags")


@dataclass
class Config:
    path: Path
    device_id: str
    name: str
    url: str
    follow_up: float
    settings: Settings
    revision: int
    wake: dict[str, Any] | None
    last_url: str = ""

    @classmethod
    def load(cls, path: Path) -> Config:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fresh = not path.exists()
        data = {} if fresh else tomlkit.parse(path.read_text()).unwrap()
        state = path.with_suffix(".state.json")
        # Old clients used this sidecar as the authoritative applied state. A revision in
        # TOML means migration already completed, even after a crash before unlink.
        if state.exists() and "revision" not in data:
            saved = json.loads(state.read_text())
            for key in ("device_id", "settings", "revision"):
                data[key] = saved[key]
        device = identifier(data["device_id"]) if "device_id" in data else str(uuid4())
        name = data.get("name", socket.gethostname())
        follow = data.get("follow_up", 30.0)
        revision = data.get("revision", 0)
        if not isinstance(name, str) or not name or type(follow) not in (int, float) or not 0 < follow <= 300:
            raise ValueError("Invalid name or follow_up")
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid revision")
        url = data.get("url", "")
        last = data.get("last_url", "")
        if last != "" and not endpoint(last).startswith("wss://"):
            raise ValueError("Expected secure cache URL")
        wake = _marina() if fresh else data.get("wake")
        if wake is not None and not isinstance(wake, dict):
            raise ValueError("Expected [wake] table")
        config = cls(
            path,
            device,
            name,
            endpoint(url) if url != "" else "",
            follow,
            Settings(**data.get("settings", {})),
            revision,
            wake,
            last,
        )
        config._write(config.settings, revision, last)
        state.unlink(missing_ok=True)
        return config

    def _write(self, settings: Settings, revision: int, last: str) -> None:
        original = self.path.read_text() if self.path.exists() else ""
        doc = tomlkit.parse(original)
        doc.update(
            device_id=self.device_id,
            name=self.name,
            url=self.url,
            last_url=last,
            follow_up=self.follow_up,
            revision=revision,
        )
        if "settings" not in doc:
            doc["settings"] = tomlkit.table()
        table = doc["settings"]
        if not isinstance(table, dict):
            raise ValueError("Expected [settings] table")
        table.update(asdict(settings))
        if self.wake is not None and "wake" not in doc:
            doc["wake"] = self.wake
        content = tomlkit.dumps(doc)
        if original == content:
            return
        file = NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False)
        try:
            with file:
                file.write(content)
            os.replace(file.name, self.path)
        finally:
            Path(file.name).unlink(missing_ok=True)

    def save(self, settings: Settings, revision: int) -> None:
        self._write(settings, revision, self.last_url)
        self.settings = settings
        self.revision = revision

    def cache_url(self, url: str) -> None:
        if url != self.last_url:
            self._write(self.settings, self.revision, url)
            self.last_url = url
