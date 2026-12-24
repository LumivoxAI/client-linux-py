import sys
import asyncio
import threading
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
        self.name = "lumivox-123e4567-e89b-42d3-a456-426614174000"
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
    def __init__(
        self, sample_rate: int, num_channels: int, *, queue_size_ms: int, loop: asyncio.AbstractEventLoop
    ) -> None:
        self.frames: list[Any] = []
        self.loop = loop
        self.closed = threading.Event()

    async def capture_frame(self, frame: Any) -> None:
        self.frames.append(frame)

    async def aclose(self) -> None:
        self.closed.set()


class FakeRTC:
    TrackPublishOptions = SimpleNamespace
    subscribe_on_publish = False
    subscription_available = True
    reconnect_on_connect = False
    rooms: list[FakeRoom] = []

    class ParticipantKind:
        PARTICIPANT_KIND_AGENT = "agent"

    class DataPacketKind:
        KIND_RELIABLE = 1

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
    monkeypatch.setattr(client_rtc, "ADMISSION_SECONDS", 0.01)
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(maxsize=1)
    pcm = np.array([1, 2], dtype=np.int16)
    source.put_nowait(pcm)

    with pytest.raises(TimeoutError):
        await client_rtc.converse("wss://example.test", "opaque", source, _noop, _noop_state)

    assert source.get_nowait() is pcm
    assert FakeRTC.rooms[0].disconnected


@pytest.mark.asyncio
@pytest.mark.parametrize("ready_after", [90.0, 96.0])
async def test_cold_agent_subscribes_then_becomes_ready_within_one_budget(
    fake_livekit: None, monkeypatch: pytest.MonkeyPatch, ready_after: float
) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time
    elapsed = 0.0
    monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
    monkeypatch.setattr(client_rtc, "time", SimpleNamespace(monotonic=loop.time))
    monkeypatch.setattr(FakeParticipant, "attributes", {"lk.agent.state": "thinking"})
    FakeRTC.subscribe_on_publish = True
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(maxsize=1)
    source.put_nowait(np.array([1, 2], dtype=np.int16))
    states: list[str] = []
    subscribed = asyncio.Event()
    release = asyncio.Event()

    async def subscription(self: FakePublication) -> None:
        subscribed.set()
        await release.wait()

    monkeypatch.setattr(FakePublication, "wait_for_subscription", subscription)
    task = asyncio.create_task(client_rtc.converse("wss://example.test", "opaque", source, _noop, states.append))
    await subscribed.wait()
    elapsed = 23.0
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not task.done() and not source.empty() and not states
    release.set()
    room = FakeRTC.rooms[0]
    participant = room.remote_participants["agent"]
    await asyncio.sleep(0.001)
    elapsed = ready_after
    await asyncio.sleep(0.001)
    if ready_after == 96.0:
        with pytest.raises(TimeoutError, match="did not become ready"):
            await asyncio.wait_for(task, 1)
        assert not source.empty() and not states and room.disconnected
        return
    assert not task.done() and not source.empty() and not states
    participant.attributes.update({"lumivox.ready": "1", "lk.agent.state": "listening"})
    room.handlers["participant_attributes_changed"](participant.attributes, participant)
    with pytest.raises(ConnectionError, match="audio stream ended"):
        await task
    assert source.empty() and states == ["listening"]


@pytest.mark.asyncio
async def test_cancel_during_native_start_keeps_loop_live_and_releases_source(
    fake_livekit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = asyncio.get_running_loop()
    started: asyncio.Future[FakeAudioSource] = loop.create_future()
    release = threading.Event()

    def create(name: str, source: FakeAudioSource) -> object:
        loop.call_soon_threadsafe(started.set_result, source)
        assert release.wait(2), "capture loop blocked by native startup"
        return object()

    monkeypatch.setattr(FakeRTC.LocalAudioTrack, "create_audio_track", create)
    source_queue: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(1)
    task = asyncio.create_task(client_rtc.converse("wss://example.test", "opaque", source_queue, _noop, _noop_state))
    try:
        source = await asyncio.wait_for(started, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not source.closed.is_set() and source.loop is loop
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert source.closed.is_set() and not FakeRTC.rooms


@pytest.mark.asyncio
async def test_only_selected_ready_agent_can_signal_user_speech(fake_livekit: None) -> None:
    source: asyncio.Queue[client_rtc.PCM] = asyncio.Queue(1)
    admitted = asyncio.Event()
    events: list[tuple[bool, int]] = []
    replies: list[tuple[str, int, int, int]] = []
    room_names: list[str] = []
    connections: list[float] = []
    states: list[str] = []
    task = asyncio.create_task(
        client_rtc.converse(
            "wss://example.test",
            "opaque",
            source,
            _noop,
            states.append,
            admitted=admitted.set,
            connected=connections.append,
            user_speech=lambda active, sequence: events.append((active, sequence)),
            reply=lambda *event: replies.append(event),
            room_name=room_names.append,
        )
    )
    try:
        await asyncio.wait_for(admitted.wait(), 1)
        assert len(connections) == 1 and connections[0] >= 0
        room = FakeRTC.rooms[0]
        agent = room.remote_participants["agent"]
        other = FakeParticipant()
        other.identity = "a-new-agent"
        other.attributes = {"lumivox.ready": "1", "lk.agent.state": "speaking"}
        room.handlers["participant_connected"](other)
        room.handlers["participant_attributes_changed"](other.attributes, other)
        assert states == ["listening"]
        agent.attributes = dict(other.attributes)
        room.handlers["participant_attributes_changed"](agent.attributes, agent)
        assert states == ["listening", "speaking"]
        packet = SimpleNamespace(participant=agent, data=b"start:1", topic="lumivox.user_speech", kind=1)
        send = room.handlers["data_received"]
        for change in (
            dict(participant=None),
            dict(participant=other),
            dict(participant=FakeParticipant()),
            dict(kind=0),
            dict(data=b"start!"),
            dict(data=b"start:0"),
            dict(data=b"start:01"),
            dict(data=b"start:12345678901"),
            dict(data=b"start:1\n"),
            dict(topic="other"),
        ):
            send(SimpleNamespace(**(vars(packet) | change)))
        send(packet)
        packet.topic = "lumivox.reply"
        packet.data = b"begin:5"
        send(SimpleNamespace(**(vars(packet) | {"participant": other})))
        assert not replies
        packet.topic = "lumivox.user_speech"
        packet.data = b"end:2"
        send(packet)
        packet.data = b"start:1"  # Valid duplicates and reorder are preserved for Session.
        send(packet)
        for data, expected in (
            (b"begin:8", ("begin", 8, 0, 0)),
            (b"done:8:12:3", ("done", 8, 12, 3)),
            (b"cancel:9:0:0", ("cancel", 9, 0, 0)),
        ):
            packet.topic = "lumivox.reply"
            packet.data = data
            send(packet)
            assert replies[-1] == expected
        before = len(replies)
        for data in (b"Begin:8", b"begin:0", b"done:8:0:3", b"done:8:3:0", b"done:08:2:3", b"done:8:2:0 "):
            packet.data = data
            send(packet)
        assert len(replies) == before
        room.handlers["participant_attributes_changed"]({"lumivox.ready": "0"}, agent)
        send(packet)
        assert events == [(True, 1), (False, 2), (True, 1)]
        assert room_names == ["lumivox-123e4567-e89b-42d3-a456-426614174000"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
    sent: list[int] = []

    with pytest.raises(ConnectionError, match="audio stream ended"):
        await client_rtc.converse(
            "wss://example.test", "opaque", source, _collect(played), states.append, sent=sent.append
        )

    assert source.empty()
    assert len(played) == 1
    np.testing.assert_array_equal(played[0], np.array([9, 10], dtype=np.int16))
    assert states == ["listening"]
    assert sent == [2]
    assert FakeRTC.rooms[0].disconnected


async def _noop(pcm: client_rtc.PCM) -> None:
    pass


def _collect(played: list[client_rtc.PCM]) -> Callable[[client_rtc.PCM], Awaitable[None]]:
    async def play(pcm: client_rtc.PCM) -> None:
        played.append(pcm)

    return play


def _noop_state(value: str) -> None:
    pass
