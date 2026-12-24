"""Workspace-only acceptance: synthetic PipeWire graph, private SFU, research hub and test agent."""

import os
import json
import signal
import socket
import asyncio
import secrets
import argparse
import subprocess
from uuid import uuid4
from pathlib import Path
from contextlib import AsyncExitStack
from collections.abc import Callable

import numpy as np
import livekit.api as api
from livekit import rtc
from lumivox_research.devices import DeviceHub

SFU_SIGNAL_PORT = 17880
RTC_TCP_PORT = 17881
RTC_UDP_PORT = 17882
URL = f"ws://127.0.0.1:{SFU_SIGNAL_PORT}"


def assert_private_ports_free() -> None:
    for port, kind in (
        (SFU_SIGNAL_PORT, socket.SOCK_STREAM),
        (RTC_TCP_PORT, socket.SOCK_STREAM),
        (RTC_UDP_PORT, socket.SOCK_DGRAM),
    ):
        with socket.socket(socket.AF_INET, kind) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as exc:
                raise RuntimeError(f"Private RTC port 127.0.0.1:{port} is already in use") from exc


async def collect_client_events(client: asyncio.subprocess.Process, events: list[dict[str, object]]) -> None:
    assert client.stdout is not None
    while line := await client.stdout.readline():
        try:
            event = json.loads(line)
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("event") == "turn_latency":
            events.append(event)
        elif event.get("event") in {"capture_failed", "conversation_ended"}:
            print(event["event"], event.get("reason"), event.get("error"), flush=True)


def assert_latency_correlation(events: list[dict[str, object]]) -> None:
    correlated = [
        event for event in events if (event.get("reply"), event.get("turn"), event.get("speech_end")) == (1, 1, 3)
    ]
    assert correlated, f"No turn_latency for reply/turn/speech_end 1/1/3: {events}"
    for event in correlated:
        assert event.get("quality") in {"estimated", "unknown"}, event
        if event["quality"] == "estimated":
            assert isinstance(event.get("estimated_response_ms"), (int, float)), event
            assert event.get("reason") is None, event
        else:
            assert event.get("estimated_response_ms") is None, event
            assert isinstance(event.get("reason"), str) and event["reason"], event
    assert any(event.get("quality") == "estimated" for event in correlated), correlated
    print(f"turn_latency correlation and quality OK: {correlated}", flush=True)


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not check():
            await asyncio.sleep(0.05)


async def terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
        await process.communicate()


async def stop_client(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
    await process.wait()


async def wait_for_mic() -> None:
    async with api.LiveKitAPI(URL, "devkey", "secret") as admin, asyncio.timeout(6):
        while True:
            for room in (await admin.room.list_rooms(api.ListRoomsRequest())).rooms:
                participants = await admin.room.list_participants(api.ListParticipantsRequest(room=room.name))
                if any(peer.tracks for peer in participants.participants):
                    return
            await asyncio.sleep(0.05)


async def latency(
    stack: AsyncExitStack,
    room: rtc.Room,
    stream: rtc.AudioStream,
    feed: asyncio.subprocess.Process,
    source: rtc.AudioSource,
) -> float:
    monitor = await asyncio.create_subprocess_exec(
        "pw-cat",
        "-r",
        "--raw",
        "--target",
        "lumivox.isolated.mic",
        "--channels",
        "1",
        "--rate",
        "16000",
        "-",
        stdout=asyncio.subprocess.PIPE,
    )
    stack.push_async_callback(terminate, monitor)
    tones = (500, 700, 1100)
    clock = asyncio.get_running_loop().time
    ready = False

    async def markers(remote: bool) -> list[float]:
        times: list[float] = []
        assert monitor.stdout is not None
        for number, tone in enumerate(tones, 1):
            while True:
                if remote:
                    event = await anext(stream)
                    wave = np.frombuffer(event.frame.data, dtype="<i2")
                    if not ready:
                        # WebRTC comfort noise is not necessarily digital zero.
                        assert np.min(wave) > -100 and np.max(wave) < 100, "audio before agent readiness"
                else:
                    wave = np.frombuffer(await monitor.stdout.readexactly(320), dtype="<i2")
                if np.max(wave) > 1000 and np.argmax(abs(np.fft.rfft(wave))) * 16000 == tone * wave.size:
                    times.append(clock())
                    break
            if remote:
                await room.local_participant.publish_data(
                    f"start:{number}".encode("ascii"), reliable=True, topic="lumivox.user_speech"
                )
                quiet = 0
                while quiet < 1600:
                    frame = (await anext(stream)).frame
                    wave = np.frombuffer(frame.data, dtype="<i2")
                    quiet = quiet + wave.size if np.max(wave) < 500 and np.min(wave) > -500 else 0
                await room.local_participant.publish_data(
                    f"end:{number}".encode("ascii"), reliable=True, topic="lumivox.user_speech"
                )
            elif number == len(tones):
                while True:
                    wave = np.frombuffer(await monitor.stdout.readexactly(320), dtype="<i2")
                    if np.max(wave) < 500 and np.min(wave) > -500:
                        times.append(clock())
                        break
        return times

    signal = np.zeros(7 * 48000, dtype="<i2")
    for hz, start, duration in zip(tones, (200, 4700, 6200), (1500, 400, 400), strict=True):
        signal[start * 48 : (start + duration) * 48] = 8000 * np.sin(np.arange(duration * 48) * 2 * np.pi * hz / 48000)
    async with asyncio.TaskGroup() as group:
        local = group.create_task(markers(False))
        remote = group.create_task(markers(True))
        group.create_task(feed.communicate(signal.tobytes()))
        await asyncio.sleep(1.15)
        ready = True
        await room.local_participant.set_attributes({"lumivox.ready": "1", "lk.agent.state": "listening"})
    mic_end = local.result().pop()
    delays = [round(1000 * (b - a)) for a, b in zip(local.result(), remote.result(), strict=True)]
    print(f"Private mic → RTC receiver (ms), admission held 1150 ms: {delays}", flush=True)
    assert delays[0] > 750 and all(-50 <= delay < 350 for delay in delays[1:]), delays
    sink = await asyncio.create_subprocess_exec(
        "pw-cat",
        "-r",
        "--raw",
        "--target",
        "lumivox.isolated.speaker",
        "--properties",
        "{ stream.capture.sink = true }",
        "--channels",
        "1",
        "--rate",
        "16000",
        "-",
        stdout=asyncio.subprocess.PIPE,
    )
    stack.push_async_callback(terminate, sink)
    assert sink.stdout is not None
    await asyncio.wait_for(sink.stdout.readexactly(320), 3)

    async def detect_reply() -> float:
        assert sink.stdout is not None
        while True:
            wave = np.frombuffer(await sink.stdout.readexactly(320), dtype="<i2")
            if np.max(wave) > 500 and np.argmax(abs(np.fft.rfft(wave))) == 9:
                return (clock() - mic_end) * 1000

    await room.local_participant.publish_data(b"begin:1", reliable=True, topic="lumivox.reply")
    reply_wave = (8000 * np.sin(np.arange(320) * 2 * np.pi * 900 / 16000)).astype("<i2")
    reply_frame = rtc.AudioFrame(reply_wave.tobytes(), 16000, 1, 320)
    async with asyncio.TaskGroup() as replies:
        detected = replies.create_task(asyncio.wait_for(detect_reply(), 3))
        for _ in range(20):
            await source.capture_frame(reply_frame)
        await source.wait_for_playout()
        await room.local_participant.publish_data(b"done:1:1:3", reliable=True, topic="lumivox.reply")
    print(f"Private mic end → sink monitor (ms): {detected.result():.1f}", flush=True)
    return detected.result()


async def main() -> None:
    if os.environ.get("LUMIVOX_ISOLATED_PIPEWIRE") != "1":
        raise RuntimeError("Run just rtc-smoke inside the isolated launcher")
    assert_private_ports_free()
    # A full 64-chunk queue at this quantum covers only ~170 ms of native RTC startup.
    subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "128"], check=True)
    os.environ["LIVEKIT_URL"] = URL
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", default=".venv/bin/lumivox-client")
    parser.add_argument("--extension")
    parser.add_argument("--latency", action="store_true")
    args = parser.parse_args()
    measure = args.latency
    device = str(uuid4())
    secret = secrets.token_hex(32)
    root = Path.home()
    async with AsyncExitStack() as stack:
        sfu = await asyncio.create_subprocess_exec(
            "../data/tools/livekit-1.14.1/livekit-server",
            "--dev",
            "--bind",
            "127.0.0.1",
            "--config-body",
            f"port: {SFU_SIGNAL_PORT}\nrtc:\n  tcp_port: {RTC_TCP_PORT}\n  udp_port: {RTC_UDP_PORT}",
            stderr=asyncio.subprocess.DEVNULL,
        )
        stack.push_async_callback(terminate, sfu)
        hub = DeviceHub(credentials={device: secret}, directory=root / "hub")
        await hub.start(0)
        port = hub.port
        stack.push_async_callback(hub.close)
        config = root / "test.toml"
        config.write_text(f'''name="isolated"
device_id="{device}"
url="ws://127.0.0.1:{hub.port}"
follow_up={10.0 if measure else 2.0}
[settings]
microphone="lumivox.isolated.mic"
speaker="lumivox.isolated.speaker"
''')
        # Reserve a port without listening. Only the client gets this unreachable proxy.
        blocked = stack.enter_context(socket.socket())
        blocked.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{blocked.getsockname()[1]}"
        keys = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
        proxies = dict.fromkeys(keys, proxy)
        client = await asyncio.create_subprocess_exec(
            args.client,
            "--config",
            str(config),
            "run",
            env={**os.environ, **proxies, "LUMIVOX_DEVICE_TOKEN": secret},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        client_events: list[dict[str, object]] = []
        output_reader = asyncio.create_task(collect_client_events(client, client_events))
        stack.push_async_callback(stop_client, client)
        await until(lambda: bool(hub.snapshot()) and hub.snapshot()[0]["online"])
        assert sfu.returncode is None and not hub.snapshot()[0]["active"]
        settings = hub.snapshot()[0]["settings"]
        assert settings["aec"]
        await hub.configure(device, dict(settings, muted=True))
        await until(lambda: hub.snapshot()[0]["revision"] == 1)
        client.send_signal(signal.SIGUSR1)
        await asyncio.sleep(0.25)
        assert not hub.snapshot()[0]["active"]
        await hub.configure(device, dict(settings, volume=0.8))
        await until(lambda: hub.snapshot()[0]["revision"] == 2)
        await hub.management("start", device)
        await until(lambda: hub.snapshot()[0]["active"])
        async with api.LiveKitAPI(URL, "devkey", "secret") as admin:
            async with asyncio.timeout(8):
                rooms = (await admin.room.list_rooms(api.ListRoomsRequest())).rooms
                while not rooms:
                    await asyncio.sleep(0.05)
                    rooms = (await admin.room.list_rooms(api.ListRoomsRequest())).rooms
            name = rooms[0].name
        grant = (
            api.AccessToken("devkey", "secret")
            .with_identity("test-agent")
            .with_kind("agent")
            .with_grants(api.VideoGrants(room_join=True, room=name, can_update_own_metadata=True))
            .to_jwt()
        )
        room = rtc.Room()
        incoming: asyncio.Future[rtc.AudioStream] = asyncio.get_running_loop().create_future()

        @room.on("track_subscribed")
        def receive(
            track: rtc.Track, publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant
        ) -> None:
            if not incoming.done():
                incoming.set_result(rtc.AudioStream(track, sample_rate=16000, num_channels=1, capacity=100))

        await room.connect(URL, grant)
        stack.push_async_callback(room.disconnect)
        source = rtc.AudioSource(16000, 1, queue_size_ms=60)
        stack.push_async_callback(source.aclose)
        await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("reply", source))
        stream = await asyncio.wait_for(incoming, 10)
        stack.push_async_callback(stream.aclose)
        if args.extension:
            maps = Path(f"/proc/{client.pid}/maps").read_text()
            if not any(line.endswith(f" {args.extension}") for line in maps.splitlines()):
                raise RuntimeError(f"Client did not load {args.extension}")
            if any(name in maps for name in ("/libgst", "/_gi.", "/libgirepository")):
                raise RuntimeError("Unexpected GStreamer or GI runtime in client")
            print(f"RTC client loaded {args.extension} without GStreamer/GI", flush=True)
        ports = subprocess.check_output(["pw-link", "-i"], text=True).splitlines()
        mic = next(p for p in ports if p.startswith("lumivox.isolated.mic:"))
        subprocess.run(["pw-link", "lumivox.isolated.feed:monitor_MONO", mic], check=True)
        feed = await asyncio.create_subprocess_exec(
            "pw-cat",
            "-p",
            "--raw",
            "--target",
            "lumivox.isolated.feed",
            "--channels",
            "1",
            "--rate",
            "48000",
            "-",
            stdin=asyncio.subprocess.PIPE,
        )
        stack.push_async_callback(terminate, feed)
        if measure:
            measured = await latency(stack, room, stream, feed, source)
            await until(lambda: bool(client_events))
            client.send_signal(signal.SIGINT)
            assert await asyncio.wait_for(client.wait(), 6) == 0
            await asyncio.wait_for(output_reader, 2)
            assert_latency_correlation(client_events)
            estimate = client_events[0]["estimated_response_ms"]
            assert isinstance(estimate, (int, float)) and abs(estimate - measured) < 100, (estimate, measured)
            return
        injection = asyncio.create_task(
            feed.communicate((8000 * np.sin(np.arange(48000) * 2 * np.pi * 500 / 48000)).astype("<i2").tobytes())
        )
        before = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.25)
        # WebRTC may synthesize comfort silence even if the publisher never submits audio.
        while before.done():
            wave = np.frombuffer(before.result().frame.data, dtype="<i2")
            assert np.min(wave) > -100 and np.max(wave) < 100, "audio before agent readiness"
            before = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
        await room.local_participant.set_attributes({"lumivox.ready": "1", "lk.agent.state": "listening"})
        async with asyncio.timeout(6):
            event = await before
            while True:
                wave = np.frombuffer(event.frame.data, dtype="<i2")
                if np.max(wave) > 1000 and np.argmax(abs(np.fft.rfft(wave))) * 16000 == 500 * wave.size:
                    break
                event = await anext(stream)
        await injection
        print("mute + admission + 500 Hz uplink OK", flush=True)
        await hub.configure(device, dict(settings, volume=0.6))
        await until(lambda: hub.snapshot()[0]["revision"] == 3)
        assert hub.snapshot()[0]["active"]
        monitor = await asyncio.create_subprocess_exec(
            "pw-cat",
            "-r",
            "--raw",
            "--target",
            "lumivox.isolated.speaker",
            "--properties",
            "{ stream.capture.sink = true }",
            "--channels",
            "1",
            "--rate",
            "16000",
            "-",
            stdout=asyncio.subprocess.PIPE,
        )
        stack.push_async_callback(terminate, monitor)
        assert monitor.stdout is not None
        wave = (8000 * np.sin(np.arange(320) * 2 * np.pi * 900 / 16000)).astype("<i2")
        frame = rtc.AudioFrame(wave.tobytes(), 16000, 1, 320)
        await room.local_participant.set_attributes({"lk.agent.state": "speaking"})
        for _ in range(35):
            await source.capture_frame(frame)
        async with asyncio.timeout(3):
            while True:
                wave = np.frombuffer(await monitor.stdout.readexactly(640), dtype="<i2")
                if np.max(wave) > 500 and np.argmax(abs(np.fft.rfft(wave))) == 18:
                    break
        # Do not let an unread recording pipe stall the private graph during longer turns.
        await terminate(monitor)
        await room.local_participant.set_attributes({"lk.agent.state": "listening"})
        await asyncio.sleep(1)
        assert hub.snapshot()[0]["active"], "follow-up expired before playback finished"
        # No local speech. The agent hears a new turn before the two-second follow-up expires.
        await room.local_participant.publish_data(b"start:1", reliable=True, topic="lumivox.user_speech")
        await asyncio.sleep(2)
        assert hub.snapshot()[0]["active"], "server speech lost at local expiry"
        await room.local_participant.publish_data(b"end:1", reliable=True, topic="lumivox.user_speech")
        await asyncio.sleep(2.2)
        assert hub.snapshot()[0]["active"], "response grace lost"
        await room.local_participant.publish_data(b"begin:1", reliable=True, topic="lumivox.reply")
        await room.local_participant.set_attributes({"lk.agent.state": "speaking"})
        for _ in range(20):
            await source.capture_frame(frame)
        await source.wait_for_playout()
        await room.local_participant.set_attributes({"lk.agent.state": "listening"})
        await room.local_participant.publish_data(b"done:1:1:1", reliable=True, topic="lumivox.reply")
        async with asyncio.timeout(3):
            await until(lambda: not hub.snapshot()[0]["active"])
        print("live volume + 900 Hz downlink + numbered server speech/reply + follow-up expiry OK", flush=True)
        for action in ("local", "remote", "disconnect"):
            client.send_signal(signal.SIGUSR1)
            await until(lambda: hub.snapshot()[0]["active"])
            await wait_for_mic()
            if action == "local":
                client.send_signal(signal.SIGUSR2)
            elif action == "remote":
                await hub.stop(device)
            else:
                await hub.close()
            await until(lambda: not hub.snapshot()[0]["active"])
            print(f"{action} stop OK", flush=True)
        replacement = DeviceHub(credentials={device: secret}, directory=root / "hub")
        await replacement.start(port)
        stack.push_async_callback(replacement.close)
        await until(lambda: bool(replacement.snapshot()))
        assert not replacement.snapshot()[0]["active"] and replacement.snapshot()[0]["revision"] == 3
        print("remote stop + reconnect without replay OK", flush=True)
        client.send_signal(signal.SIGINT)
        assert await asyncio.wait_for(client.wait(), 6) == 0
        await asyncio.wait_for(output_reader, 2)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 40))
