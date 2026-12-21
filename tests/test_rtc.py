import sys
import asyncio
from types import SimpleNamespace
from typing import Any
from collections.abc import Callable, Awaitable

import numpy as np
import pytest

from lumivox_client_linux import rtc as client_rtc


class FakeTrack:
    kind = "audio"


class FakeParticipant:
    identity = "agent"
    kind = "agent"
    attributes = {"lumivox.ready": "1", "lk.agent.state": "listening"}
    track_publications: dict[str, Any] = {}


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.remote_participants = {"agent": FakeParticipant()}
        self.local_participant = self
        self.disconnected = False

    def on(self, event: str, callback: Any) -> None:
        self.handlers[event] = callback

    async def connect(self, url: str, token: str) -> None:
        if FakeRTC.reconnect_on_connect:
            self.handlers["reconnecting"]()

    async def publish_track(self, track: Any, options: Any) -> Any:
        if FakeRTC.subscribe_on_publish:
            participant = self.remote_participants["agent"]
            self.handlers["track_subscribed"](FakeTrack(), None, participant)
        return FakePublication()

    async def disconnect(self) -> None:
        self.disconnected = True


class FakePublication:
    async def wait_for_subscription(self) -> None:
        if not FakeRTC.subscription_available:
            await asyncio.Future()


class FakeAudioSource:
    def __init__(self, sample_rate: int, num_channels: int) -> None:
        self.frames: list[Any] = []

    async def capture_frame(self, frame: Any) -> None:
        self.frames.append(frame)

    async def aclose(self) -> None:
        return


class FakeRTC:
    TrackPublishOptions = SimpleNamespace
    subscribe_on_publish = False
    subscription_available = True
    reconnect_on_connect = False
    rooms: list[FakeRoom] = []

    class ParticipantKind:
        PARTICIPANT_KIND_AGENT = "agent"

    class TrackKind:
        KIND_AUDIO = "audio"

    class TrackSource:
        SOURCE_MICROPHONE = "microphone"

    Track = FakeTrack
    RemoteAudioTrack = FakeTrack
    RemoteParticipant = FakeParticipant

    AudioSource = FakeAudioSource

    @staticmethod
    def AudioFrame(**kwargs: Any) -> Any:
        return SimpleNamespace(**kwargs)

    class LocalAudioTrack:
        @staticmethod
        def create_audio_track(name: str, source: Any) -> object:
            return object()

    class Room(FakeRoom):
        def __init__(self) -> None:
            super().__init__()
            FakeRTC.rooms.append(self)

    class AudioStream:
        def __init__(self, track: Any, *, sample_rate: int, num_channels: int, capacity: int) -> None:
            self.track = track

        async def aclose(self) -> None:
            self.track = None

        def __aiter__(self) -> Any:
            async def frames() -> Any:
                yield SimpleNamespace(frame=SimpleNamespace(data=np.array([9, 10], dtype=np.int16)))

            return frames()


@pytest.fixture
def fake_livekit(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeRTC.rooms = []
    FakeRTC.subscribe_on_publish = False
    FakeRTC.subscription_available = True
    FakeRTC.reconnect_on_connect = False
    monkeypatch.setitem(sys.modules, "livekit", SimpleNamespace(rtc=FakeRTC))


@pytest.mark.asyncio
async def test_timeout_does_not_consume_source_without_microphone_subscription(
    fake_livekit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRTC.subscription_available = False
    monkeypatch.setattr(client_rtc, "_READY_TIMEOUT_SECONDS", 0.01)
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(maxsize=1)
    pcm = np.array([1, 2], dtype=np.int16)
    source.put_nowait(pcm)

    with pytest.raises(TimeoutError):
        await client_rtc.converse("wss://example.test", "opaque", source, _noop, _noop_state)

    assert source.get_nowait() is pcm
    assert FakeRTC.rooms[0].disconnected


@pytest.mark.asyncio
async def test_reconnect_fails_closed_without_dequeuing_source(fake_livekit: None) -> None:
    FakeRTC.reconnect_on_connect = True
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(maxsize=1)
    pcm = np.array([3], dtype=np.int16)
    source.put_nowait(pcm)

    with pytest.raises(ConnectionError, match="lost"):
        await client_rtc.converse("wss://example.test", "opaque", source, _noop, _noop_state)

    assert source.get_nowait() is pcm
    assert FakeRTC.rooms[0].disconnected


@pytest.mark.asyncio
async def test_publishes_and_plays_only_after_agent_audio_subscription(fake_livekit: None) -> None:
    FakeRTC.subscribe_on_publish = True
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(maxsize=1)
    await source.put(np.array([1, 2], dtype=np.int16))
    played: list[client_rtc.PCM] = []
    states: list[str] = []

    with pytest.raises(ConnectionError, match="audio stream ended"):
        await client_rtc.converse("wss://example.test", "opaque", source, _collect(played), states.append)

    assert source.empty()
    assert len(played) == 1
    np.testing.assert_array_equal(played[0], np.array([9, 10], dtype=np.int16))
    assert states == ["listening"]
    assert FakeRTC.rooms[0].disconnected


async def _noop(pcm: client_rtc.PCM) -> None:
    pass


def _collect(played: list[client_rtc.PCM]) -> Callable[[client_rtc.PCM], Awaitable[None]]:
    async def play(pcm: client_rtc.PCM) -> None:
        played.append(pcm)

    return play


def _noop_state(value: str) -> None:
    pass
