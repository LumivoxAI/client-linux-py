"""Local installation identity and last successfully applied settings."""

from __future__ import annotations

import os
import json
import tomllib
from uuid import UUID, uuid4
from typing import Any
from pathlib import Path
from tempfile import NamedTemporaryFile
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit


def endpoint(value: str) -> str:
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
    microphone: str
    speaker: str
    muted: bool = False
    volume: float = 1.0
    aec: bool = False

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v for v in (self.microphone, self.speaker)):
            raise ValueError("Expected microphone and speaker IDs")
        if type(self.volume) not in (int, float) or not 0 <= self.volume <= 1:
            raise ValueError("Invalid volume")
        if not isinstance(self.aec, bool) or not isinstance(self.muted, bool):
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

    @classmethod
    def load(cls, path: Path) -> Config:
        with path.open("rb") as file:
            data = tomllib.load(file)
        state = path.with_suffix(".state.json")
        saved = json.loads(state.read_text()) if state.exists() else {}
        device = identifier(saved.get("device_id") or data.get("device_id", str(uuid4())))
        name = data["name"]
        follow = data.get("follow_up", 5.0)
        if not isinstance(name, str) or not name or type(follow) not in (int, float) or not 0 < follow <= 300:
            raise ValueError("Invalid name or follow_up")
        config = cls(
            state,
            device,
            name,
            endpoint(data.get("url", "ws://127.0.0.1:17433")),
            follow,
            Settings(**saved.get("settings", data["settings"])),
            saved.get("revision", 0),
            data.get("wake"),
        )
        if not saved:
            config.save(config.settings, 0)
        return config

    def save(self, settings: Settings, revision: int) -> None:
        file = NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False)
        try:
            with file:
                json.dump(dict(device_id=self.device_id, settings=asdict(settings), revision=revision), file)
            os.replace(file.name, self.path)
        finally:
            Path(file.name).unlink(missing_ok=True)
        self.settings = settings
        self.revision = revision
