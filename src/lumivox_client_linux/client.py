"""One control connection owns all media and activation state."""

import time
import asyncio
from uuid import uuid4
from typing import Any
from dataclasses import asdict, replace

import numpy as np
import aiohttp
from numpy.typing import NDArray
from lumivox_devicelab import Xvf3800Error, DevicelabError, Xvf3800Session
from lumivox_core.logger import Logger

from .rtc import ADMISSION_SECONDS, converse
from .xvf import Array, Direction, Observation
from .wake import Wake
from .audio import Audio, CaptureError, choose, describe, snapshots
from .bridge import rtc_endpoint
from .config import Config, Settings, endpoint
from .uplink import Uplink, WakeBuffer
from .latency import TurnLatency
from .firmware import Firmware
from .telemetry import Telemetry

type PCM = NDArray[np.int16]


def rms(samples: PCM) -> float:
    x = samples.astype(np.float32)
    return float(np.sqrt(np.mean(x * x))) / 32768


class Session:
    def __init__(
        self,
        config: Config,
        logger: Logger,
        ws: aiohttp.ClientWebSocketResponse,
        wake: Wake | None,
        pin: bytes | None = None,
        firmware: Firmware | None = None,
    ) -> None:
        self.config = config
        self.log = logger
        self.ws = ws
        self.wake = wake
        self.pin = pin
        self.firmware = firmware or Firmware(config)
        self._install: asyncio.Task[None] | None = None
        self._progress: asyncio.Queue[str] = asyncio.Queue()
        self.audio = Audio(logger, config.settings)
        self.array = Array(config, logger)
        self._poll: asyncio.Task[Observation] | None = None
        self._direction: Direction | None = None
        self._speaker = ""
        self._retry_at: float | None = None
        self._retry_allowed = 0.0
        self.actual = {"microphone": "", "speaker": ""}
        self.error = ""
        self.request = ""
        self._requested = 0.0
        self._telemetry_drops = 0
        self.media: asyncio.Task[None] | None = None
        self.source = Uplink(wake=self.wake is not None)
        self._wake_buffer = WakeBuffer()
        self._latency = TurnLatency(logger, wake=wake is not None)
        self.deadline = 0.0
        self._user_speaking = False
        self._hold_until = 0.0
        self.agent = ""
        self._seen_speaking = False
        self.interrupted = False
        self.last_sound = 0.0
        self.speaking = False
        self.level = 0.0
        self._background = 0.0
        self.inputs: list[dict[str, str]] = []
        self.outputs: list[dict[str, str]] = []

    async def send(self, kind: str, **fields: Any) -> None:
        async with asyncio.timeout(2):
            await self.ws.send_json(dict(type=kind, **fields))

    async def activate(self, mode: str) -> None:
        if self.request or self.config.settings.muted or self.array.muted or not all(self.actual.values()):
            return
        if mode == "manual":
            self._wake_buffer.discard_idle()
        self.request = str(uuid4())
        if light := self.array.lighting:
            light.start(mode == "wake")
        self._requested = time.monotonic()
        self.deadline = self._requested + 5
        await self.send("activate", id=self.request, mode=mode, level=self.level)

    async def end(self, reason: str, *, notify: bool = True) -> None:
        previous, self.request = self.request, ""
        if reason == "media_ended" and self.media and self.media.done() and not self.media.cancelled():
            if self.media.exception() is not None:
                reason = "media_failed"
        light = self.array.lighting
        if light is not None:
            ending = "off"
            if previous and not self.config.settings.muted and not self.array.muted:
                if reason in ("denied", "uplink_overflow", "media_failed"):
                    ending = "error"
                elif reason == "expired" and not self.source.live:
                    ending = "error"
                elif reason in ("expired", "local_stop", "remote_stop", "media_ended"):
                    ending = "fade"
            light.stop(ending)
        self._user_speaking = False
        self._hold_until = 0.0
        failure = ""
        if self.media:
            self.media.cancel()
            await self.audio.silence()
            (result,) = await asyncio.gather(self.media, return_exceptions=True)
            if isinstance(result, Exception):
                failure = type(result).__name__
            self.media = None
        self._latency.close()
        if self._latency.telemetry is not None:
            self._telemetry_drops = await self._latency.telemetry.close(disconnected=reason == "session_closed")
        if previous:
            self.log.info("conversation_ended", reason=reason, error=failure)
        self.source = Uplink(wake=self.wake is not None)
        self._wake_buffer = WakeBuffer()
        self._latency = TurnLatency(self.log, wake=self.wake is not None)
        self.agent = ""
        self._seen_speaking = False
        self.level = self.last_sound = 0.0
        self._background = 0.0
        self.interrupted = self.speaking = False
        if self.wake:
            await asyncio.to_thread(self.wake.reset)
        if previous and notify:
            await self.send("end", id=previous)

    def _user_speech(self, speaking: bool) -> None:
        if not self.request or not self.source.live or speaking == self._user_speaking:
            return
        now = time.monotonic()
        self._user_speaking = speaking
        if light := self.array.lighting:
            light.speech(speaking, remote=True)
        if speaking:
            self._hold_until = now + 30
        elif now < self._hold_until:
            self._hold_until = now + 15
            # Replace any remaining first-answer grace, not a longer configured follow-up.
            self.deadline = min(self.deadline, now + max(15, self.config.follow_up))
        else:
            # Late end after a lost boundary: re-arm without granting another response window.
            self._hold_until = 0.0

    def _expires(self) -> float:
        return max(self.deadline, self._hold_until)

    def state(self, value: str) -> None:
        if value != self.agent:
            self.agent = value
            if self.request and (light := self.array.lighting):
                light.agent(value)
            if value == "thinking" and time.monotonic() >= self._hold_until:
                self.deadline = time.monotonic() + 15
            elif value == "listening" and self.last_sound:
                self.deadline = time.monotonic() + self.config.follow_up
            if value == "speaking":
                # The first state can lag its own PCM. Only re-entry signals resume or a new answer.
                if self._seen_speaking:
                    self.interrupted = False
                self._seen_speaking = True

    def _mic_queue(self) -> int:
        return self.source.samples + self.source.silence + self._wake_buffer.waiting

    async def play(self, pcm: PCM) -> None:
        if not self.request or self.interrupted:
            return
        level = rms(pcm)
        audible = level > 0.001
        if audible:
            self.last_sound = time.monotonic()
            if self._hold_until and not self._user_speaking:
                self._hold_until = 0.0
                self.deadline = self.last_sound + self.config.follow_up
        if time.monotonic() - self.last_sound < 0.15:
            latency = self._latency
            first = latency.starts_audio(time.monotonic_ns()) if audible else None
            receipt = await self.audio.play(pcm)
            if not receipt or self.interrupted or not self.request or latency is not self._latency:
                return
            if light := self.array.lighting:
                light.playback(self.audio.playback_seconds, level, pcm.size)
            if first:
                accepted = time.monotonic_ns()
                offset = int(np.argmax((pcm > 32) | (pcm < -32)))
                latency.accepted(
                    first,
                    accepted,
                    self._mic_queue(),
                    self.audio.playback_seconds(),
                    self.audio.progress(receipt, offset),
                )

    async def capture(self, pcm: PCM) -> None:
        if self.config.settings.muted or self.array.muted or not self.actual["speaker"]:
            return
        positions = self._latency.positions
        positions.capture(pcm.size, self.audio.generation, self.audio.span, self.audio.discontinuity)
        if self.audio.discontinuity and self.wake:
            await asyncio.to_thread(self.wake.reset)
            self._wake_buffer = WakeBuffer()
            self._background = 0.0
        # Estimate post-AEC level over recent capture, not the first delayed pre-roll block.
        level = rms(pcm)
        self.level = max(level, self.level * 0.5 ** (len(pcm) / 16000))
        if self.wake:
            if not self._wake_buffer.capture(self.source, pcm, positions.total):
                await self.end("uplink_overflow")
                return
            chunks = await asyncio.to_thread(self.wake.process, pcm)
        else:
            chunks = [(pcm, level > 0.02, False)]
        light = self.array.lighting
        if light is not None and self.request:
            light.microphone(level, pcm.size)
        for chunk, speech, activated in chunks:
            unsent = self._wake_buffer.classified(chunk) if self.wake else chunk
            if not self.request:
                # WakeLab marks its exact policy pre-roll as activated. Earlier idle PCM stays local.
                if not activated:
                    continue
                await self.activate("wake")
                if light is not None:
                    light.microphone(level, pcm.size)
            # Activation stays latched through silence. Preserve its first block, not every empty-queue refill.
            protect = speech or (activated and not self.source.live and not self.source.samples)
            if not protect:
                # WakeLab may release a short answer as non-speech after the input has gone quiet.
                # Track only non-speech; a sustained step takes 0.5 s to reach half its level.
                energy = rms(chunk) if self.wake else level
                protect = energy > max(0.001, 2 * self._background)
                if self.wake:
                    weight = 0.5 ** (chunk.size / 8000)
                    self._background = weight * self._background + (1 - weight) * energy
            end = positions.total - self._wake_buffer.undecided
            if unsent is not None and not self.source.offer(unsent, protect, end=end):
                await self.end("uplink_overflow")
                return
            trailing = 0
            if speech:
                signal = (chunk > 32) | (chunk < -32)
                trailing = int(np.argmax(signal[::-1])) if signal.any() else chunk.size
            positions.local(end, chunk.size, speech, protect, self._mic_queue(), trailing)
            if light is not None:
                light.speech(speech)
            if self.media is None:
                continue
            now = time.monotonic()
            if speech and not self.speaking and (self.audio.playing() or self.agent == "speaking"):
                self.interrupted = True
                self._latency.interrupt()
                await self.audio.silence()
                if light is not None:
                    light.cut()
            if self.source.live:
                if speech or self.audio.playing() or now - self.last_sound < 0.15:
                    self.deadline = now + self.config.follow_up
                elif self.speaking and self.agent == "thinking":
                    self.deadline = now + 15
            self.speaking = speech

    async def report(self, kind: str = "state", error: str = "") -> None:
        fields = self.array.fields(bool(self.actual["microphone"]))
        fields.update(self.firmware.fields(self.array))
        if kind == "state" and self._direction is not None and all(self.actual.values()):
            xvf = fields["xvf"]
            if xvf.get("doa") and xvf["physical_mute"] is False and not self.config.settings.muted:
                observed, sample = self._direction
                xvf["direction"] = dict(sample, age_ms=int((time.monotonic() - observed) * 1000))
        await self.send(
            kind,
            **({"name": self.config.name} if kind == "hello" else {}),
            microphones=self.inputs,
            speakers=self.outputs,
            settings=asdict(self.config.settings),
            revision=self.config.revision,
            actual=self.actual,
            error=error or self.error,
            **fields,
        )

    async def _stop_poll(self) -> None:
        self._direction = None
        if self._poll is not None:
            self._poll.cancel()
            await asyncio.gather(self._poll, return_exceptions=True)
            self._poll = None

    def _array_failure(self, code: str) -> None:
        self.firmware.invalidate()
        self.array.error = code
        self.error = f"array unavailable: {code}"
        self.log.warning("xvf_failed", reason=code)
        now = time.monotonic()
        if code == "unhealthy" and now >= self._retry_allowed:
            self._retry_at = now + 1
            self._retry_allowed = now + 60

    async def _observation(self) -> bool:
        """Handle control transitions inline; defer telemetry-only sends to keep draining PCM."""
        assert self._poll is not None
        task, self._poll = self._poll, None
        try:
            status, direction = task.result()
        except Xvf3800Error as exc:
            self._direction = None
            await self.end("xvf_failed")
            await self.audio.close()
            self.audio = Audio(self.log, self.config.settings)
            self.actual = {"microphone": "", "speaker": ""}
            self._array_failure(exc.code)
            if exc.code != "unhealthy":
                self.array.snapshot = None
        else:
            previous = self.array.observation or self.array.snapshot
            publish = direction is not None or self._direction is not None
            self._direction = direction
            if light := self.array.lighting:
                light.physical_mute(status.physical_mute is True)
            if previous is not None and (status.physical_mute, status.buttons) == (
                previous.physical_mute,
                previous.buttons,
            ):
                return publish
            self.array.observation = status
            if self.array.muted:
                self.firmware.invalidate("muted")
                await self.end("physical_mute")
        await self.report()
        return False

    async def refresh(self, *, force: bool = False) -> None:
        if self.request or self._install or self.firmware.blocked:
            return
        inputs, outputs = await asyncio.to_thread(snapshots, self.log)
        self.inputs, self.outputs = describe(inputs), describe(outputs)
        preferred = self.config.settings
        mic = choose(
            inputs,
            preferred.microphone,
            preferred.microphone_fallback and preferred.microphone not in self.config.bindings,
        )
        speaker = choose(outputs, preferred.speaker, preferred.speaker_fallback)
        if mic and mic != preferred.microphone:
            try:
                if await asyncio.to_thread(Xvf3800Session.is_candidate, device_id=mic, kind="microphone"):
                    mic = ""
            except DevicelabError:
                mic = ""
        if speaker and speaker != preferred.speaker:
            try:
                if await asyncio.to_thread(Xvf3800Session.is_candidate, device_id=speaker, kind="speaker"):
                    speaker = ""
            except DevicelabError:
                speaker = ""
        updated = replace(preferred, microphone=preferred.microphone or mic, speaker=preferred.speaker or speaker)
        if updated != preferred:
            self.config.save(updated, self.config.revision)
        route = {"microphone": mic, "speaker": speaker}
        self.error = "" if mic and speaker else "audio unavailable"
        if (
            not force
            and route == self.actual
            and not self.array.error
            and (mic or preferred.microphone not in self.config.bindings)
        ):
            return
        self.firmware.invalidate()
        await self.end("route_changed")
        await self._stop_poll()
        await self.audio.close()
        self._speaker = speaker
        await self.array.select(updated.microphone, mic)
        await self._start_route(mic)

    async def _start_route(self, mic: str) -> None:
        self._retry_at = None
        route = {"microphone": mic, "speaker": self._speaker}
        self.actual = {"microphone": "", "speaker": ""}
        if self.array.error:
            self.audio = Audio(self.log, self.config.settings)
            self.error = "array unavailable"
            return
        self.error = "" if all(route.values()) else "audio unavailable"
        self.audio = Audio(
            self.log,
            replace(self.config.settings, microphone=mic, speaker=self._speaker),
            array=self.array.owner,
            source_channels=self.array.snapshot.channels if self.array.snapshot else 0,
            channel=self.array.channel,
        )
        try:
            await self.audio.start()
        except (DevicelabError, OSError, RuntimeError) as exc:
            await self.audio.close()
            self.actual = {"microphone": "", "speaker": ""}
            self.error = f"audio startup failed: {type(exc).__name__}"
            if self.array.owner is not None:
                self._array_failure(exc.code if isinstance(exc, Xvf3800Error) else "io")
        else:
            self.actual = route

    async def configure(self, message: dict[str, Any]) -> None:
        revision = message["revision"]
        old = self.config.settings
        error = ""
        try:
            raw = message["settings"]
            if type(revision) is not int or revision < self.config.revision or raw.keys() != asdict(old).keys():
                raise ValueError
            new = Settings(**raw)
            if (
                new.microphone != old.microphone
                and new.microphone
                and not any(d["id"] == new.microphone for d in self.inputs)
            ):
                raise ValueError
            if new.speaker != old.speaker and new.speaker and not any(d["id"] == new.speaker for d in self.outputs):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            error = "invalid settings"
        else:
            if new != old and new == replace(old, volume=new.volume):
                try:
                    await self.audio.volume(new)
                    self.config.save(new, revision)
                except (DevicelabError, OSError):
                    await self.audio.volume(old)
                    error = "cannot apply volume"
            elif new != old or revision != self.config.revision:
                try:
                    self.config.save(new, revision)
                except OSError:
                    error = "cannot save settings"
                else:
                    if new != old:
                        if new.muted and self.array.lighting is not None:
                            self.array.lighting.stop()
                        if self.request:
                            await self.end("muted" if new.muted else "settings_changed")
                        await self.refresh(force=True)
        await self.report(error=error)

    async def _maintenance(self, message: dict[str, Any]) -> None:
        fw = self.firmware
        owner = self.array.owner
        if self.request or owner is None or not fw.accepts(message, self.array, self.actual["microphone"]):
            await self.report(error="busy or stale firmware request")
            return
        if message["action"] == "preflight":
            fw.invalidate()
            fw.status = replace(fw.status, id=message["id"], target=message["target"], phase="checking", error="")
            await self.report()
            await fw.preflight(owner)
            await self.report()
            return
        if message["action"] != "flash" or not fw.consume(message["id"]):
            await self.report(error="invalid firmware confirmation")
            return
        quiesced = False
        try:
            await self.report()
            await self.end("maintenance", notify=False)
            await self._stop_poll()
            await self.audio.close()
            self.audio = Audio(self.log, self.config.settings)
            self.actual = {"microphone": "", "speaker": ""}
            self._retry_at = None
            await self.array.close(strict=True)
            quiesced = True
        finally:
            if not quiesced:
                fw.fail("io")
        loop = asyncio.get_running_loop()

        def progress(phase: str) -> None:
            if phase != "checking":
                loop.call_soon_threadsafe(self._progress.put_nowait, phase)

        self._install = asyncio.create_task(fw.install(self.log, progress))

    async def receive(self, message: dict[str, Any]) -> None:
        kind = message["type"]
        if self._install or self.firmware.blocked:
            return
        if kind == "xvf_firmware":
            await self._maintenance(message)
            return
        if kind in ("configure", "xvf_lighting", "xvf_configure"):
            self.firmware.invalidate()
        if kind == "configure":
            await self.configure(message)
        elif kind == "xvf_lighting":
            accepted = self.array.accept(message)
            if light := self.array.lighting:
                light.rejected = not accepted
            await self.report(error="" if accepted else "invalid or stale lighting settings")
        elif kind == "xvf_configure":
            if self.array.accept(message):
                await self.end("settings_changed")
                await self._stop_poll()
                await self.audio.close()
                await self.array.apply()
                await self._start_route(self.array.microphone)
                await self.report()
            else:
                await self.report(error="invalid or stale array settings")
        elif kind == "start" and not self.request:
            await self.activate("manual")
        elif self.request and message.get("id") == self.request:
            if kind in ("stop", "deny"):
                reason = "remote_stop" if kind == "stop" else "denied"
                if kind == "deny" and message.get("reason") in ("muted", "lost"):
                    reason = message["reason"]
                await self.end(reason, notify=False)
            elif kind == "grant" and self.media is None:
                url = endpoint(message["url"])
                granted = time.monotonic()
                self.deadline = granted + ADMISSION_SECONDS
                request = self.request
                telemetry = None
                if message.get("telemetry") is True:
                    telemetry = Telemetry(self.ws, request, self._requested, granted, self._telemetry_drops)
                    self._latency.telemetry = telemetry

                def admitted() -> None:
                    now = time.monotonic()
                    self.deadline = now + 30
                    if telemetry is not None:
                        telemetry.activation(now)
                    if self.request == request and (light := self.array.lighting):
                        light.admitted()

                latency, source = self._latency, self.source

                def user_speech(speaking: bool, number: int) -> None:
                    if self.request == request and source.live and latency.remote(speaking, number):
                        self._user_speech(speaking)

                def sent(size: int) -> None:
                    latency.positions.sent(source.dequeued, size)

                async def run_media() -> None:
                    async with rtc_endpoint(url, self.pin) as local_url:
                        await converse(
                            local_url,
                            message["token"],
                            self.source,
                            self.play,
                            self.state,
                            admission_deadline=self.deadline,
                            admitted=admitted,
                            connected=telemetry.connected if telemetry is not None else None,
                            room_name=latency.room,
                            user_speech=user_speech,
                            reply=latency.reply,
                            sent=sent,
                        )

                self.media = asyncio.create_task(run_media())

    async def run(self, commands: asyncio.Queue[str], manual: bool) -> None:
        next_refresh = time.monotonic() + 60
        pending: set[asyncio.Task[Any]] = set()
        telemetry: set[asyncio.Task[None]] = set()
        try:
            await self.refresh()
            await self.report("hello")
            self.log.info("device_online")
            if manual:
                await self.activate("manual")
            control = asyncio.create_task(self.ws.receive_json())
            command = asyncio.create_task(commands.get())
            capture: asyncio.Task[PCM] | None = None
            progress: asyncio.Task[str] | None = None
            while True:
                previous = self.audio
                pending = {control, command, *telemetry}
                if self._install is not None:
                    if progress is None:
                        progress = asyncio.create_task(self._progress.get())
                    pending.add(progress)
                if self.array.snapshot is not None and self.actual["microphone"]:
                    if self._poll is None:
                        self._poll = asyncio.create_task(self.array.observe(direction=bool(self.actual["speaker"])))
                    pending.add(self._poll)
                if self.actual["microphone"]:
                    if capture is None:
                        capture = asyncio.create_task(self.audio.read())
                    pending.add(capture)
                if self.media:
                    pending.add(self.media)
                refresh_at = min(next_refresh, self._retry_at) if self._retry_at is not None else next_refresh
                deadline = self._expires() if self.request else refresh_at
                if self.firmware.expires:
                    deadline = min(deadline, self.firmware.expires)
                timeout = max(0.0, deadline - time.monotonic())
                light = self.array.lighting
                writer = light.task if light else None
                # The USB owner joins its writer on release. Never cancel it with the audio tasks.
                waiting = pending | {writer} if writer else pending
                if self._install is not None:
                    waiting = waiting | {self._install}
                done, _ = await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if self.firmware.expires and time.monotonic() >= self.firmware.expires:
                    self.firmware.invalidate("expired")
                    await self.report()
                if progress is not None and progress in done:
                    if self._install is not None and not self._install.done():
                        self.firmware.status.phase = progress.result()
                        await self.report()
                    progress = None
                for sent in done:
                    if sent in telemetry:
                        telemetry.remove(sent)
                        sent.result()
                if self._poll in done and await self._observation():
                    # At most one new send per second, each bounded by send's two-second deadline.
                    update = asyncio.create_task(self.report())
                    telemetry.add(update)
                    pending.add(update)
                if not self.request and time.monotonic() >= refresh_at:
                    await self.refresh()
                    await self.report()
                    next_refresh = time.monotonic() + 60
                if self.request and self.media in done:
                    await self.end("media_ended")
                if control in done:
                    message = control.result()
                    if not isinstance(message, dict):
                        raise ValueError("Invalid control frame")
                    await self.receive(message)
                    control = asyncio.create_task(self.ws.receive_json())
                    pending.add(control)
                if command in done:
                    if not self._install and not self.firmware.blocked:
                        if command.result() == "stop":
                            await self.end("local_stop")
                        else:
                            await self.activate("manual")
                    command = asyncio.create_task(commands.get())
                    pending.add(command)
                if self._install is not None and self._install in done:
                    self._install.result()
                    self._install = None
                    if progress is not None:
                        progress.cancel()
                        await asyncio.gather(progress, return_exceptions=True)
                        progress = None
                    await self.refresh(force=True)
                    await self.report()
                    next_refresh = time.monotonic() + 60
                if capture is not None and previous is not self.audio:
                    capture.cancel()
                    await asyncio.gather(capture, return_exceptions=True)
                    capture = None
                elif capture is not None and capture.done():
                    try:
                        pcm = capture.result()
                    except (DevicelabError, OSError, RuntimeError) as exc:
                        reason = str(exc) if isinstance(exc, CaptureError) else type(exc).__name__
                        self.log.warning("capture_failed", reason=reason)
                        self.firmware.invalidate()
                        await self.end("capture_failed")
                        await self.audio.close()
                        self.actual = {"microphone": "", "speaker": ""}
                        self.error = f"capture failed: {reason}"
                        await self._stop_poll()
                        if self.array.owner is not None:
                            self.array.error = "disconnected"
                            self.array.snapshot = None
                        await self.report()
                        next_refresh = time.monotonic() + 1
                    else:
                        await self.capture(pcm)
                    capture = None
                # A ready capture can contain the first speech evidence at the exact idle deadline.
                if self.request and time.monotonic() >= self._expires():
                    if self.source.live and (self.speaking or self.audio.playing()):
                        self.deadline = time.monotonic() + self.config.follow_up
                    else:
                        await self.end("expired")
                if light is not None and light is self.array.lighting and writer in done and light.task is writer:
                    light.task = None
                    if light.dirty:
                        await self.report()
        finally:
            for task in pending:
                task.cancel()
            try:
                self.firmware.invalidate()
                if self._install is not None:
                    await asyncio.shield(self._install)
                await self.end("session_closed", notify=False)
            finally:
                await asyncio.gather(*pending, return_exceptions=True)
                try:
                    await self.audio.close()
                finally:
                    await self.array.close()
