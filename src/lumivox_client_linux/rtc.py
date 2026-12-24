from __future__ import annotations

import re
import time
import asyncio
from typing import TYPE_CHECKING, cast
from collections.abc import Callable, Awaitable

import numpy as np
import numpy.typing as npt

if TYPE_CHECKING:
    from livekit import rtc

PCM = npt.NDArray[np.int16]
_SIGNALING_TIMEOUT_SECONDS = 20.0
# Server initialize_process_timeout is 90 s; include signaling and readiness propagation.
ADMISSION_SECONDS = 95.0
_AGENT_STATE_ATTRIBUTE = "lk.agent.state"
_SEQUENCE_RE = re.compile(rb"(?:start|end):([1-9][0-9]{0,9})\Z")
_REPLY_BEGIN_RE = re.compile(rb"begin:([1-9][0-9]{0,9})\Z")
_REPLY_RESULT_RE = re.compile(rb"(done|cancel):([1-9][0-9]{0,9}):([1-9][0-9]{0,9}|0):([1-9][0-9]{0,9}|0)\Z")


async def converse(
    url: str,
    token: str,
    source: asyncio.Queue[PCM],
    play: Callable[[PCM], Awaitable[None]],
    state: Callable[[str], None],
    *,
    admission_deadline: float | None = None,
    admitted: Callable[[], None] | None = None,
    connected: Callable[[float], None] | None = None,
    user_speech: Callable[[bool, int], None] | None = None,
    reply: Callable[[str, int, int, int], None] | None = None,
    sent: Callable[[int], None] | None = None,
    room_name: Callable[[str], None] | None = None,
) -> None:
    """Publish bounded mono 16 kHz microphone PCM and play audio from the agent.

    Source consumption starts only after the agent is ready and the local
    microphone publication is subscribed. Input arrays are writable mono
    16 kHz int16 PCM. Connection interruptions and agent departure fail closed.
    """
    from livekit import rtc

    if source.maxsize <= 0:
        raise ValueError("source queue must be bounded")

    if admission_deadline is None:
        admission_deadline = time.monotonic() + ADMISSION_SECONDS
    loop = asyncio.get_running_loop()

    def create_microphone() -> tuple[rtc.AudioSource, rtc.LocalAudioTrack]:
        # Native WebRTC initialization can outlast the capture queue. Keep SDK timers on our loop.
        # Keep backlog in Uplink, where silence is still distinguishable from speech.
        source = rtc.AudioSource(16_000, 1, queue_size_ms=20, loop=loop)
        return source, rtc.LocalAudioTrack.create_audio_track("microphone", source)

    creating = asyncio.create_task(asyncio.to_thread(create_microphone))
    try:
        audio_source, microphone = await asyncio.shield(creating)
    except asyncio.CancelledError:
        # A running native call cannot be cancelled. Release its handle without connecting.
        audio_source, _ = await creating
        await audio_source.aclose()
        raise
    room = rtc.Room()
    ready = asyncio.Event()
    stopped = asyncio.Event()
    mic_subscribed = asyncio.Event()
    incoming_tracks: asyncio.Queue[tuple[rtc.RemoteParticipant, rtc.RemoteAudioTrack]] = asyncio.Queue()
    ready_agents: dict[str, rtc.RemoteParticipant] = {}
    agent_identity: str | None = None
    last_state: str | None = None

    def fail(*_: object) -> None:
        stopped.set()

    def is_agent(participant: rtc.RemoteParticipant) -> bool:
        return participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT

    def update_state(participant: rtc.RemoteParticipant) -> None:
        nonlocal last_state
        if agent_identity is None or participant is not ready_agents.get(agent_identity) or stopped.is_set():
            return
        value = participant.attributes.get(_AGENT_STATE_ATTRIBUTE)
        if value in {"speaking", "listening", "thinking"} and value != last_state:
            last_state = value
            state(value)

    def refresh_ready() -> None:
        nonlocal agent_identity
        if agent_identity is None and ready_agents and mic_subscribed.is_set():
            agent_identity = sorted(ready_agents)[0]
            ready.set()

    def on_data(packet: rtc.DataPacket) -> None:
        participant = packet.participant
        if (
            (user_speech is not None or reply is not None)
            and agent_identity is not None
            and not stopped.is_set()
            and participant is not None
            and participant is ready_agents.get(agent_identity)
            and is_agent(participant)
            and packet.topic in {"lumivox.user_speech", "lumivox.reply"}
            and packet.kind == rtc.DataPacketKind.KIND_RELIABLE
        ):
            if packet.topic == "lumivox.user_speech" and user_speech is not None:
                match = _SEQUENCE_RE.fullmatch(packet.data)
                if match is not None:
                    user_speech(packet.data.startswith(b"start:"), int(match.group(1)))
            elif packet.topic == "lumivox.reply" and reply is not None:
                match = _REPLY_BEGIN_RE.fullmatch(packet.data)
                if match is not None:
                    reply("begin", int(match.group(1)), 0, 0)
                    return
                match = _REPLY_RESULT_RE.fullmatch(packet.data)
                if match is not None:
                    turn, speech_end = int(match.group(3)), int(match.group(4))
                    if (turn == 0) == (speech_end == 0):
                        reply(match.group(1).decode("ascii"), int(match.group(2)), turn, speech_end)

    def on_connected(participant: rtc.RemoteParticipant) -> None:
        if not is_agent(participant):
            return
        update_state(participant)
        if participant.attributes.get("lumivox.ready") == "1":
            ready_agents[participant.identity] = participant
        refresh_ready()

    def on_attributes_changed(changed: dict[str, str], participant: rtc.RemoteParticipant) -> None:
        if not is_agent(participant):
            return
        update_state(participant)
        if changed.get("lumivox.ready") == "1":
            ready_agents[participant.identity] = participant
            refresh_ready()
        elif "lumivox.ready" in changed:
            ready_agents.pop(participant.identity, None)
            if agent_identity == participant.identity:
                fail()

    def on_track_subscribed(
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        if is_agent(participant) and track.kind == rtc.TrackKind.KIND_AUDIO:
            incoming_tracks.put_nowait((participant, cast(rtc.RemoteAudioTrack, track)))

    def on_track_unsubscribed(
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        if is_agent(participant) and track.kind == rtc.TrackKind.KIND_AUDIO and agent_identity == participant.identity:
            fail()

    def on_participant_disconnected(participant: rtc.RemoteParticipant) -> None:
        if is_agent(participant):
            ready_agents.pop(participant.identity, None)
            if agent_identity == participant.identity:
                fail()

    room.on("data_received", on_data)
    room.on("participant_connected", on_connected)
    room.on("participant_attributes_changed", on_attributes_changed)
    room.on("track_subscribed", on_track_subscribed)
    room.on("track_unsubscribed", on_track_unsubscribed)
    room.on("participant_disconnected", on_participant_disconnected)
    room.on("reconnecting", fail)
    room.on("disconnected", fail)

    sender: asyncio.Task[None] | None = None
    receiver: asyncio.Task[None] | None = None
    stop_waiter: asyncio.Task[bool] | None = None
    try:
        started = time.monotonic()
        await asyncio.wait_for(room.connect(url, token), timeout=_SIGNALING_TIMEOUT_SECONDS)
        if connected is not None:
            connected(time.monotonic() - started)
        if room_name is not None:
            room_name(room.name)
        # Publish updates the SDK's SID map after native acknowledgement. Cancelling
        # that await can orphan a local_track_published event during immediate stop.
        publishing = asyncio.create_task(
            room.local_participant.publish_track(
                microphone, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
            )
        )
        try:
            publication = await asyncio.wait_for(asyncio.shield(publishing), timeout=_SIGNALING_TIMEOUT_SECONDS)
        finally:
            if not publishing.done():
                await asyncio.wait_for(asyncio.gather(publishing, return_exceptions=True), timeout=2)
        for participant in room.remote_participants.values():
            on_connected(participant)

        subscription_task = asyncio.create_task(publication.wait_for_subscription())
        stop_waiter = asyncio.create_task(stopped.wait())
        try:
            done, _ = await asyncio.wait(
                {subscription_task, stop_waiter},
                timeout=max(0.0, admission_deadline - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError("LiveKit agent did not subscribe to the microphone")
            if stop_waiter in done and stopped.is_set():
                raise ConnectionError("LiveKit connection or agent was lost before microphone subscription")
            await subscription_task
            mic_subscribed.set()
            refresh_ready()
        finally:
            if not subscription_task.done():
                subscription_task.cancel()
            await asyncio.gather(subscription_task, return_exceptions=True)

        ready_task = asyncio.create_task(ready.wait())
        try:
            done, _ = await asyncio.wait(
                {ready_task, stop_waiter},
                timeout=max(0.0, admission_deadline - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError("LiveKit agent did not become ready")
            if stop_waiter in done and stopped.is_set():
                raise ConnectionError("LiveKit connection or agent was lost before readiness")
        finally:
            if not ready_task.done():
                ready_task.cancel()
            await asyncio.gather(ready_task, return_exceptions=True)
        if stopped.is_set() or agent_identity is None:
            raise ConnectionError("LiveKit conversation ended before the agent was ready")
        if admitted is not None:
            admitted()
        update_state(ready_agents[agent_identity])

        async def send_microphone() -> None:
            while True:
                pcm = await source.get()
                frame = rtc.AudioFrame(
                    data=memoryview(pcm).cast("B"),
                    sample_rate=16_000,
                    num_channels=1,
                    samples_per_channel=pcm.size,
                )
                await audio_source.capture_frame(frame)
                if sent is not None:
                    sent(pcm.size)

        async def receive_agent() -> None:
            while True:
                participant, track = await incoming_tracks.get()
                if participant is not ready_agents.get(agent_identity):
                    continue
                stream = rtc.AudioStream(track, sample_rate=16_000, num_channels=1, capacity=50)
                try:
                    async for event in stream:
                        if stopped.is_set():
                            raise ConnectionError("LiveKit agent disconnected")
                        frame = event.frame
                        await play(np.frombuffer(frame.data, dtype=np.int16))
                finally:
                    await stream.aclose()
                raise ConnectionError("LiveKit agent audio stream ended")

        sender = asyncio.create_task(send_microphone())
        receiver = asyncio.create_task(receive_agent())
        done, pending = await asyncio.wait({sender, receiver, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
        for running in pending:
            running.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if stopped.is_set():
            raise ConnectionError("LiveKit connection or agent was lost")
        await next(iter(done))
    finally:
        for task in (sender, receiver, stop_waiter):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (sender, receiver, stop_waiter) if task is not None),
            return_exceptions=True,
        )
        try:
            await room.disconnect()
        finally:
            await audio_source.aclose()
