"""One editable installation document. Pairing secrets live separately."""

from __future__ import annotations

import os
import json
import math
import socket
from uuid import UUID, uuid4
from typing import Any
from pathlib import Path
from tempfile import NamedTemporaryFile
from dataclasses import field, asdict, replace, dataclass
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


type ControlValue = bool | int | float | str


@dataclass(frozen=True)
class XvfPreference:
    revision: int = 0
    channel: int | None = None
    values: dict[str, ControlValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self.revision) is not int or not 0 <= self.revision < 2**63:
            raise ValueError("Invalid XVF revision")
        if self.channel is not None and (type(self.channel) is not int or self.channel < 0):
            raise ValueError("Invalid XVF channel")
        if not isinstance(self.values, dict) or any(
            type(value) not in (bool, int, float, str) or (isinstance(value, float) and not math.isfinite(value))
            for value in self.values.values()
        ):
            raise ValueError("Invalid XVF controls")


@dataclass(frozen=True)
class LightingPreference:
    revision: int = 0
    enabled: bool = False
    brightness: int = 60

    def __post_init__(self) -> None:
        if type(self.revision) is not int or not 0 <= self.revision < 2**63:
            raise ValueError("Invalid lighting revision")
        if type(self.enabled) is not bool or type(self.brightness) is not int or not 1 <= self.brightness <= 100:
            raise ValueError("Invalid lighting preference")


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
    xvf: dict[tuple[str, str], XvfPreference] = field(default_factory=dict)
    bindings: dict[str, str] = field(default_factory=dict)
    lighting: dict[tuple[str, str], LightingPreference] = field(default_factory=dict)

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
        config.bindings = data.get("xvf_bindings", {})
        if not isinstance(config.bindings, dict) or not all(isinstance(v, str) for v in config.bindings.values()):
            raise ValueError("Invalid XVF bindings")
        for entry in data.get("xvf", []):
            identity = entry.pop("unit"), entry.pop("profile")
            if not all(isinstance(v, str) and v for v in identity) or identity in config.xvf:
                raise ValueError("Invalid XVF identity")
            config.xvf[identity] = XvfPreference(**entry)
        for entry in data.get("xvf_lighting", []):
            identity = entry.pop("unit"), entry.pop("profile")
            if not all(isinstance(v, str) and v for v in identity) or identity in config.lighting:
                raise ValueError("Invalid lighting identity")
            config.lighting[identity] = LightingPreference(**entry)
        config._write(config.settings, revision, last)
        state.unlink(missing_ok=True)
        return config

    def _write(self, settings: Settings, revision: int, last: str, *, array: bool = False) -> None:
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
        if array:
            doc["xvf_bindings"] = self.bindings
            if self.lighting:
                doc["xvf_lighting"] = [
                    dict(unit=unit, profile=profile, **asdict(pref)) for (unit, profile), pref in self.lighting.items()
                ]
            if self.xvf:
                doc["xvf"] = [
                    dict(
                        unit=unit,
                        profile=profile,
                        revision=pref.revision,
                        values=pref.values,
                        **({"channel": pref.channel} if pref.channel is not None else {}),
                    )
                    for (unit, profile), pref in self.xvf.items()
                ]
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

    def bind_xvf(self, microphone: str, unit: str) -> None:
        if self.bindings.get(microphone) != unit:
            updated = self.bindings | {microphone: unit}
            config = replace(self, bindings=updated)
            config._write(self.settings, self.revision, self.last_url, array=True)
            self.bindings = updated

    def save_lighting(self, key: tuple[str, str], pref: LightingPreference) -> None:
        updated = self.lighting | {key: pref}
        replace(self, lighting=updated)._write(self.settings, self.revision, self.last_url, array=True)
        self.lighting = updated

    def save_xvf(self, key: tuple[str, str], pref: XvfPreference) -> None:
        updated = self.xvf | {key: pref}
        config = replace(self, xvf=updated)
        config._write(self.settings, self.revision, self.last_url, array=True)
        self.xvf = updated

    def save(self, settings: Settings, revision: int) -> None:
        self._write(settings, revision, self.last_url)
        self.settings = settings
        self.revision = revision

    def cache_url(self, url: str) -> None:
        if url != self.last_url:
            self._write(self.settings, self.revision, url)
            self.last_url = url
