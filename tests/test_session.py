import asyncio
from types import SimpleNamespace
from typing import Any, cast
from pathlib import Path
from dataclasses import asdict
from unittest.mock import Mock

import numpy as np
import pytest
import aiohttp
from lumivox_devicelab import SourceSpan, AudioDevice, DeviceSnapshot, PlaybackTiming, Xvf3800Session, PlaybackReceipt
from lumivox_core.logger import Logger

from lumivox_client_linux import client
from lumivox_client_linux.wake import Wake
from lumivox_client_linux.audio import Audio
from lumivox_client_linux.client import Session
from lumivox_client_linux.config import Config


@pytest.fixture(autouse=True)
def generic_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Xvf3800Session, "is_candidate", Mock(return_value=False))
    monkeypatch.setattr(Xvf3800Session, "probe", Mock(return_value=None))


class _WebSocket:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, False, 1, "true", True])
async def test_grant_timing_before_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: object) -> None:
    now = 10.0
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now))
    ws = _WebSocket()
    session = Session(
        Config.load(tmp_path / "test.toml"), Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, ws), None
    )
    session.actual = {"speaker": "out", "microphone": "in"}

    async def media(*args: Any, **kwargs: Any) -> None:
        nonlocal now
        if kwargs["connected"]:
            kwargs["connected"](0.0126)
        now += 0.125
        kwargs["admitted"]()
        reply = kwargs["reply"]
        reply("begin", 1, 0, 0)
        reply("cancel", 1, 0, 0)
        reply("begin", 2, 0, 0)
        reply("cancel", 2, 3, 4)
        reply("cancel", 2, 3, 4)
        reply("begin", 3, 0, 0)
        reply("done", 3, 5, 6)  # Finalized only during teardown.

    monkeypatch.setattr(client, "converse", media)
    await session.activate("manual")
    request = session.request
    now += 0.25
    grant: dict[str, Any] = dict(type="grant", id=request, url="ws://localhost", token="private")
    if flag is not None:
        grant["telemetry"] = flag
    await session.receive(grant)
    assert session.media
    await session.media
    await session.end("media_ended")
    assert ws.messages[-1] == {"type": "end", "id": request}
    if flag is not True:
        assert len(ws.messages) == 2
        return
    activation, cancelled, closed = ws.messages[1:-1]
    assert activation == dict(
        type="activation_latency",
        id=request,
        drops=0,
        outcome="admitted",
        request_to_grant_ms=250,
        grant_to_admit_ms=125,
        rtc_connect_ms=13,
    )
    assert cancelled == dict(
        type="latency",
        id=request,
        drops=0,
        reply=2,
        turn=3,
        speech_end=4,
        local_detector="level",
        quality="unknown",
        reason="cancelled",
        estimated_response_ms=None,
        local_speech_end_to_accept_ms=None,
        speech_end_to_accept_ms=None,
        mic_queue_at_speech_end_ms=None,
        mic_queue_ms=None,
        playback_queue_ms=None,
        source_gap_frames=None,
        missing_frames=None,
    )
    assert closed == dict(cancelled, reply=3, turn=5, speech_end=6, reason="session_closed")


@pytest.mark.asyncio
async def test_stalled_telemetry_does_not_block_control_or_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _WebSocket()
    config = Config.load(tmp_path / "test.toml")
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: 10.0))
    blocked = asyncio.Event()
    attempts: list[str] = []

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "activation_latency" and not attempts:
            attempts.append(message["id"])
            blocked.set()
            await asyncio.Future[None]()
        ws.messages.append(message)

    async def media(*args: Any, **kwargs: Any) -> None:
        if not attempts:
            kwargs["admitted"]()
            await blocked.wait()
            for i in range(1, 41):
                kwargs["reply"]("begin", i, 0, 0)
                kwargs["reply"]("cancel", i, i, i)
        else:
            raise ConnectionError("private")

    monkeypatch.setattr(ws, "send_json", send)
    monkeypatch.setattr(client, "converse", media)
    async with asyncio.timeout(2):
        for connection in range(2):
            session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, ws), None)
            session.actual = {"speaker": "out", "microphone": "in"}
            for _ in range(2 if not connection else 1):
                await session.activate("manual")
                request = session.request
                await session.receive(
                    dict(type="grant", id=request, url="ws://localhost", token="opaque", telemetry=True)
                )
                assert session.media
                await asyncio.wait({session.media})
                await session.end("media_ended")
                assert ws.messages[-1] == dict(type="end", id=request)
    assert attempts == [ws.messages[0]["id"]]
    assert [m["type"] for m in ws.messages] == ["activate", "end"] + ["activate", "activation_latency", "end"] * 2
    for index, drops in ((3, 41), (6, 0)):
        assert ws.messages[index] == dict(
            type="activation_latency",
            id=ws.messages[index - 1]["id"],
            drops=drops,
            outcome="not_admitted",
            request_to_grant_ms=0,
            grant_to_admit_ms=None,
            rtc_connect_ms=None,
        )


@pytest.mark.asyncio
async def test_manual_quiet_word_survives_backlogged_silence(tmp_path: Path) -> None:
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, _WebSocket()), None)
    session.actual = {"speaker": "out", "microphone": "in"}
    session.request = "manual"
    word = np.full(320, 4000, dtype=np.int16)
    quiet_word = np.full(3200, 100, dtype=np.int16)
    await session.capture(word)
    await session.capture(word)
    assert await session.source.get() is word
    await session.capture(np.zeros(32000, dtype=np.int16))
    await session.capture(quiet_word)
    await session.capture(np.zeros(32000, dtype=np.int16))
    parts = []
    while not session.source.empty():
        parts.append(await session.source.get())
    assert any(part is quiet_word for part in parts)


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [0, 100])
async def test_latched_wake_keeps_delayed_short_answer_but_trims_steady_noise(tmp_path: Path, background: int) -> None:
    config = Config.load(tmp_path / "test.toml")
    wake = Mock(spec=Wake)
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, _WebSocket()), wake)
    session.actual = {"speaker": "out", "microphone": "in"}
    word = np.full(320, 4000, dtype=np.int16)
    quiet = np.full(512, background, dtype=np.int16)
    answer = np.full(3200, 4 * background + 80, dtype=np.int16)
    wake.process.return_value = [(word, True, True), (word, True, True)]
    await session.capture(np.concatenate([word, word]))
    assert await session.source.get() is word
    gap = [(quiet, False, True)] * 100
    wake.process.return_value = [*gap, (answer, False, True), *gap]
    await session.capture(np.concatenate([part for part, _, _ in wake.process.return_value]))
    parts = []
    while not session.source.empty():
        parts.append(await session.source.get())
    assert parts[0] is word
    assert sum(part is answer for part in parts) == 1
    assert sum(part.size for part in parts) < 4 * 16000


@pytest.mark.asyncio
async def test_live_wake_forwards_undecided_once_and_still_interrupts(tmp_path: Path) -> None:
    wake = Mock(spec=Wake)
    ws = _WebSocket()
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, ws), wake)
    session.actual = {"speaker": "out", "microphone": "in"}
    signal = np.arange(8000, dtype=np.int16)
    wake.process.return_value = []
    await session.capture(signal[:500])
    assert not session.request and session.source.empty()
    wake.process.return_value = [(signal[:200], False, False), (signal[200:700], False, True)]
    await session.capture(signal[500:1000])
    assert ws.messages[0]["mode"] == "wake" and not session.source.live
    np.testing.assert_array_equal(await session.source.get(), signal[200:700])
    session.media = asyncio.create_task(asyncio.sleep(60))
    session.state("speaking")
    try:
        wake.process.return_value = []
        await session.capture(signal[1000:2600])
        raw = [await session.source.get() for _ in range(session.source.qsize())]
        np.testing.assert_array_equal(np.concatenate(raw), signal[700:2600])
        interrupted_before_vad = session.interrupted
        wake.process.return_value = [(signal[700:1200], False, True), (signal[1200:2800], True, True)]
        await session.capture(signal[2600:3000])
        assert not interrupted_before_vad and session.interrupted
        np.testing.assert_array_equal(await session.source.get(), signal[2600:3000])
        assert session.source.empty()
        # A stalled sender forces classified catch-up. One output spans both paths.
        wake.process.return_value = []
        await session.capture(signal[3000:4000])
        await session.capture(signal[4000:5500])
        assert session.source.samples == 2500
        await session.capture(signal[5500:7000])
        assert session.source.samples == 2500
        wake.process.return_value = [(signal[2800:7800], True, True)]
        await session.capture(signal[7000:8000])
        queued = [await session.source.get() for _ in range(session.source.qsize())]
        np.testing.assert_array_equal(np.concatenate(queued), signal[3000:7800])
        session.audio.discontinuity = True
        wake.process.return_value = []
        await session.capture(signal[:300])
        np.testing.assert_array_equal(await session.source.get(), signal[:300])
        assert session.source.empty()
    finally:
        await session.end("local_stop")
    session.audio.discontinuity = False
    await session.capture(signal[300:600])
    assert not session.request and session.source.empty()
    await session.activate("manual")
    session.source.live = True
    wake.process.return_value = [(signal[300:900], True, False)]
    await session.capture(signal[600:900])
    np.testing.assert_array_equal(await session.source.get(), signal[600:900])
    assert session.source.empty()


@pytest.mark.asyncio
async def test_wake_stall_recovers_on_silence_without_dropping_pending_quiet_word(tmp_path: Path) -> None:
    wake = Mock(spec=Wake)
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, _WebSocket()), wake)
    session.actual = {"speaker": "out", "microphone": "in"}
    word = np.full(2400, 4000, dtype=np.int16)
    wake.process.return_value = [(word, True, True)]
    await session.capture(word)
    assert await session.source.get() is word
    await session.capture(word)  # 150 ms of raw audio waiting for the sender.
    gap = np.zeros(32000, dtype=np.int16)
    onset = np.full(640, 90, dtype=np.int16)
    wake.process.return_value = [(gap, False, True)]
    await session.capture(np.concatenate([gap, onset]))
    assert await session.source.get() is word
    np.testing.assert_array_equal(await session.source.get(), gap[:19200])
    wake.process.return_value = []
    await session.capture(word[:160])
    queued = [await session.source.get() for _ in range(session.source.qsize())]
    np.testing.assert_array_equal(np.concatenate(queued), np.concatenate([onset, word[:160]]))


@pytest.mark.asyncio
async def test_wake_cutover_rejects_oversized_undecided_audio(tmp_path: Path) -> None:
    wake = Mock(spec=Wake)
    ws = _WebSocket()
    config = Config.load(tmp_path / "test.toml")
    log = Mock(spec=Logger)
    session = Session(config, log, cast(aiohttp.ClientWebSocketResponse, ws), wake)
    session.actual = {"speaker": "out", "microphone": "in"}
    signal = np.ones(321, dtype=np.int16)
    wake.process.return_value = [(signal[:320], True, True)]
    await session.capture(signal)
    await session.source.get()
    await session.capture(np.ones(session.source.LIMIT, dtype=np.int16))
    assert not session.request and session.source.empty()
    log.info.assert_called_with("conversation_ended", reason="uplink_overflow", error="")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["cancel", "resume", "draining", "late_state", "continuous", "reset"])
async def test_cut_blocks_tail_until_agent_reenters_speaking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    config = Config.load(tmp_path / "test.toml")
    session = Session(config, Mock(spec=Logger), cast(aiohttp.ClientWebSocketResponse, _WebSocket()), None)
    session.actual = {"speaker": "out", "microphone": "in"}
    session.request = "manual"
    tail = np.full(160, 3000, dtype=np.int16)
    first = np.full(160, 5000, dtype=np.int16)
    submitted: list[client.PCM] = []

    async def play(audio: Audio, pcm: client.PCM) -> None:
        submitted.append(pcm)

    async def silence(audio: Audio) -> None:
        await session.play(tail)  # The receiver can run while the old speaker stops.

    monkeypatch.setattr(Audio, "play", play)
    monkeypatch.setattr(Audio, "silence", silence)
    monkeypatch.setattr(Audio, "playing", lambda audio: case in ("draining", "late_state"))
    session.media = asyncio.create_task(asyncio.sleep(60))
    try:
        session.state("listening")
        if case != "late_state":
            session.state("speaking")
        if case == "draining":
            session.state("listening")
        if case in ("cancel", "continuous"):
            session._latency.reply("begin", 1, 0, 0)
        await session.capture(tail)
        if case == "reset":
            await session.end("local_stop")
            session.request = "another"
        else:
            if case != "draining":
                session.state("speaking")  # Duplicate or late first state.
            await session.play(tail)
            if case == "continuous":
                session._latency.reply("begin", 2, 0, 0)
                session.state("speaking")
                await session.play(tail)
            session.state("listening")
            for _ in range(8):
                await session.play(tail)
            if case == "cancel":
                session._latency.reply("cancel", 1, 0, 0)
                await session.play(tail)
                session.state("thinking")
                session._latency.reply("begin", 2, 0, 0)
                await session.play(tail)
            assert session.last_sound == 0
            session.state("speaking")
        await session.play(first)
        assert len(submitted) == 1 and submitted[0] is first
    finally:
        await session.end("local_stop")


@pytest.mark.asyncio
async def test_reply_timing_removes_wake_lookahead_and_requires_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now, monotonic_ns=lambda: int(now * 1e9)))
    log = Mock(spec=Logger)
    config = Config.load(tmp_path / "test.toml")
    wake = Mock(spec=Wake)
    session = Session(config, log, cast(aiohttp.ClientWebSocketResponse, _WebSocket()), wake)
    session.actual = {"speaker": "out", "microphone": "in"}
    speech = np.full(3200, 4000, dtype=np.int16)
    quiet = np.zeros(4800, dtype=np.int16)
    wake.process.return_value = [(speech, True, True), (quiet[:1600], False, True)]
    session.audio.span = SourceSpan(1, 1, 0, 24000, 48000, 99_500_000_000, None, 0, 0)
    await session.capture(np.concatenate([speech, quiet]))
    await session.source.get()
    timing = session._latency
    timing.positions.sent(session.source.dequeued, speech.size)
    monkeypatch.setattr("lumivox_client_linux.latency.time", SimpleNamespace(monotonic_ns=lambda: int(now * 1e9)))
    timing.remote(True, 1)
    timing.remote(False, 1)
    timing.reply("begin", 1, 0, 0)
    session.audio._started = True
    now = 100.2
    await session.play(quiet[:160])
    await session.play(speech[:160])  # No playback route yet.
    log.info.assert_not_called()
    speaker = Mock()
    session.audio._speaker = speaker
    speaker.submit_tracked.return_value = PlaybackReceipt(1, 0, 160)
    speaker.timing.return_value = PlaybackTiming(1, 160, 160, 160, 101_030_000_000, None, 0, 0)
    now = 101.0
    await session.play(speech[:160])
    await session.play(speech[160:320])
    timing.reply("done", 1, 1, 1)
    async with asyncio.timeout(1):
        while not log.info.called:
            await asyncio.sleep(0.001)
    log.info.assert_called_once()
    assert log.info.call_args.args == ("turn_latency",)
    assert log.info.call_args.kwargs["local_speech_end_to_accept_ms"] == 1300.1
    assert log.info.call_args.kwargs["estimated_response_ms"] == 1330.1
    assert log.info.call_args.kwargs["mic_queue_ms"] == 300
    assert log.info.call_args.kwargs["mic_queue_at_speech_end_ms"] == 500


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
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now, monotonic_ns=lambda: int(now * 1e9)))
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
        kwargs["user_speech"](True, 1)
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
