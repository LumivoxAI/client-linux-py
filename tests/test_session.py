import asyncio
from types import SimpleNamespace
from typing import Any, cast
from pathlib import Path
from dataclasses import asdict
from unittest.mock import Mock

import numpy as np
import pytest
import aiohttp
from lumivox_devicelab import AudioDevice, DeviceSnapshot
from lumivox_core.logger import Logger

from lumivox_client_linux import client
from lumivox_client_linux.audio import Audio
from lumivox_client_linux.client import Session
from lumivox_client_linux.config import Config


class _WebSocket:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


def _snapshot(name: str) -> DeviceSnapshot:
    return DeviceSnapshot((AudioDevice(name, name, False, ()),), None)


@pytest.mark.asyncio
async def test_capture_restart_reports_safe_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _WebSocket()
    log = Mock(spec=Logger)
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, log, cast(aiohttp.ClientWebSocketResponse, ws), None)
    reported = asyncio.Event()

    async def receive_json() -> None:
        await asyncio.Future[None]()

    async def start(audio: Audio) -> None:
        audio._started = True
        audio._handler.on_restart(None, RuntimeError("private device name"))

    async def send(message: dict[str, Any]) -> None:
        ws.messages.append(message)
        if message.get("error"):
            reported.set()

    monkeypatch.setattr(ws, "receive_json", receive_json, raising=False)
    monkeypatch.setattr(ws, "send_json", send)
    monkeypatch.setattr(client, "snapshots", lambda logger: (_snapshot("mic"), _snapshot("sink")))
    monkeypatch.setattr(Audio, "start", start)
    task = asyncio.create_task(session.run(asyncio.Queue(), False))
    try:
        await asyncio.wait_for(reported.wait(), 1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    reason = "Microphone restarted; audio continuity lost"
    log.warning.assert_called_once_with("capture_failed", reason=reason)
    assert ws.messages[-1]["error"] == f"capture failed: {reason}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["local", "lost_end", "late_end", "no_reply", "reply", "remote_stop", "muted", "media_failed", "disconnect"]
)
async def test_live_deadline_and_termination(mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now))
    log = Mock(spec=Logger)
    config = Config.load(tmp_path / "test.toml")
    config.follow_up = 1.0
    ws = _WebSocket()
    session = Session(config, log, cast(aiohttp.ClientWebSocketResponse, ws), None)
    incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    frames: asyncio.Queue[client.PCM] = asyncio.Queue()
    live = asyncio.Event()
    complete = asyncio.Event()
    fail = asyncio.Event()
    silence = np.zeros(320, dtype=np.int16)
    voice = np.full(320, 4000, dtype=np.int16)

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "activate":
            incoming.put_nowait(dict(type="grant", id=message["id"], url="ws://localhost", token="opaque"))
        elif message["type"] == "end" or (message["type"] == "state" and config.settings.muted):
            complete.set()

    async def media(*args: Any, **kwargs: Any) -> None:
        kwargs["admitted"]()
        session.deadline = now + 1
        kwargs["user_speech"](True)
        assert session._expires() == now + 1  # Not live yet.
        session.source.live = True
        session.last_sound = now
        live.set()
        await fail.wait()
        raise ConnectionError("private endpoint")

    async def read(audio: Audio) -> client.PCM:
        return await frames.get()

    async def start(audio: Audio) -> None:
        audio._started = True

    async def play(audio: Audio, pcm: client.PCM) -> None:
        assert pcm is voice

    monkeypatch.setattr(ws, "receive_json", incoming.get, raising=False)
    monkeypatch.setattr(ws, "send_json", send)
    monkeypatch.setattr(client, "converse", media)
    monkeypatch.setattr(client, "snapshots", lambda logger: (_snapshot("mic"), _snapshot("sink")))
    monkeypatch.setattr(Audio, "start", start)
    monkeypatch.setattr(Audio, "read", read)
    monkeypatch.setattr(Audio, "play", play)
    task = asyncio.create_task(session.run(asyncio.Queue(), True))
    try:
        async with asyncio.timeout(2):
            await live.wait()
            now = 100.99
            if mode != "local":
                session._user_speech(True)
                now = 102.0
                session.state("listening")
                session._user_speech(True)
                assert session._expires() == 130.99
            if mode == "local":
                now = 101.0
                frames.put_nowait(voice)
                assert await session.source.get() is voice
                assert session.request and session._expires() == 102.0
                now = 102.0
                frames.put_nowait(silence)
            elif mode == "lost_end":
                now = 131.0
                frames.put_nowait(silence)
            elif mode == "late_end":
                session.deadline = 132.0
                now = 131.0
                session._user_speech(True)
                session._user_speech(False)
                assert session._expires() == 132.0
                session._user_speech(True)
                assert session._expires() == 161.0
                now = 161.0
                frames.put_nowait(silence)
            elif mode in ("reply", "no_reply"):
                session._user_speech(False)
                now = 110.0
                session._user_speech(False)
                session.state("thinking")
                session.state("listening")
                assert session._expires() == 117.0
                if mode == "reply":
                    await session.play(voice)
                    assert session._expires() == 111.0
                    now = 111.0
                else:
                    now = 117.0
                frames.put_nowait(silence)
            elif mode == "remote_stop":
                await session.receive(dict(type="stop", id=session.request))
                complete.set()
            elif mode == "muted":
                settings = dict(asdict(config.settings), muted=True)
                incoming.put_nowait(dict(type="configure", revision=1, settings=settings))
            elif mode == "media_failed":
                fail.set()
            elif mode == "disconnect":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                complete.set()
            await complete.wait()
            assert not session.request
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    reason = dict.fromkeys(("local", "lost_end", "late_end", "no_reply", "reply"), "expired")
    reason["disconnect"] = "session_closed"
    events = [call for call in log.info.call_args_list if call.args == ("conversation_ended",)]
    assert len(events) == 1
    assert events[0].kwargs == {
        "reason": reason.get(mode, mode),
        "error": "ConnectionError" if mode == "media_failed" else "",
    }


@pytest.mark.asyncio
async def test_preferences_fallback_and_idle_restoration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _WebSocket()
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, ws), None)
    empty = DeviceSnapshot((), None)
    inputs, outputs = empty, empty
    opened: list[tuple[str, str]] = []

    async def start(audio: Audio) -> None:
        opened.append((audio._settings.microphone, audio._settings.speaker))

    monkeypatch.setattr(client, "snapshots", lambda logger: (inputs, outputs))
    monkeypatch.setattr(Audio, "start", start)
    await session.refresh()
    await session.report("hello")
    await session.receive({"type": "start"})
    assert not session.request and ws.messages[-1]["error"]
    assert ws.messages[-1]["actual"] == {"microphone": "", "speaker": ""}
    inputs = _snapshot("mic")
    await session.refresh()
    assert Config.load(config.path).settings.microphone == "mic"
    outputs = _snapshot("sink")
    await session.refresh()
    assert Config.load(config.path).settings.speaker == "sink"
    inputs, outputs = _snapshot("other"), _snapshot("other-sink")
    await session.refresh()
    assert opened[-1] == ("other", "other-sink")
    await session.receive({"type": "start"})
    assert ws.messages[-1] == {"type": "activate", "id": session.request, "mode": "manual", "level": 0.0}
    inputs = _snapshot("mic")
    await session.refresh()
    assert opened[-1] == ("other", "other-sink")
    await session.end("local_stop")
    await session.refresh()
    assert opened[-1] == ("mic", "other-sink")
    inputs = _snapshot("other")
    for revision, (mic, speaker) in enumerate([(False, True), (True, False), (False, False)], 1):
        settings = dict(asdict(config.settings), microphone_fallback=mic, speaker_fallback=speaker)
        await session.configure({"settings": settings, "revision": revision})
        state = ws.messages[-1]
        assert state["actual"] == {"microphone": "other" if mic else "", "speaker": "other-sink" if speaker else ""}
        assert state["revision"] == revision and state["settings"] == settings
        assert state["microphones"][0]["id"] == "other" and state["speakers"][0]["id"] == "other-sink"
    persisted = Config.load(config.path).settings
    assert (persisted.microphone, persisted.speaker) == ("mic", "sink")
    assert not persisted.microphone_fallback and not persisted.speaker_fallback
    await session.configure({"settings": dict(asdict(persisted), aec=False), "revision": 4})
    assert ws.messages[-1]["settings"]["aec"] is False
    assert not Config.load(config.path).settings.aec
