"""One control connection owns all media and activation state."""

import time
import asyncio
from uuid import uuid4
from typing import Any
from dataclasses import asdict, replace

import numpy as np
import aiohttp
from numpy.typing import NDArray
from lumivox_devicelab import DevicelabError
from lumivox_core.logger import Logger

from .rtc import ADMISSION_SECONDS, converse
from .wake import Wake
from .audio import Audio, CaptureError, choose, describe, snapshots
from .bridge import rtc_endpoint
from .config import Config, Settings, endpoint
from .uplink import Uplink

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
    ) -> None:
        self.config = config
        self.log = logger
        self.ws = ws
        self.wake = wake
        self.pin = pin
        self.audio = Audio(logger, config.settings)
        self.actual = {"microphone": "", "speaker": ""}
        self.error = ""
        self.request = ""
        self.media: asyncio.Task[None] | None = None
        self.source = Uplink()
        self.deadline = 0.0
        self._user_speaking = False
        self._hold_until = 0.0
        self.agent = ""
        self.interrupted = False
        self.last_sound = 0.0
        self.speaking = False
        self.level = 0.0
        self.inputs: list[dict[str, str]] = []
        self.outputs: list[dict[str, str]] = []

    async def send(self, kind: str, **fields: Any) -> None:
        async with asyncio.timeout(2):
            await self.ws.send_json(dict(type=kind, **fields))

    async def activate(self, mode: str) -> None:
        if self.request or self.config.settings.muted or not all(self.actual.values()):
            return
        self.request = str(uuid4())
        self.deadline = time.monotonic() + 5
        await self.send("activate", id=self.request, mode=mode, level=self.level)

    async def end(self, reason: str, *, notify: bool = True) -> None:
        previous, self.request = self.request, ""
        self._user_speaking = False
        self._hold_until = 0.0
        failure = ""
        if self.media:
            self.media.cancel()
            await self.audio.silence()
            (result,) = await asyncio.gather(self.media, return_exceptions=True)
            if isinstance(result, Exception):
                failure = type(result).__name__
                if reason == "media_ended":
                    reason = "media_failed"
            self.media = None
        if previous:
            self.log.info("conversation_ended", reason=reason, error=failure)
        self.source = Uplink()
        self.agent = ""
        self.level = self.last_sound = 0.0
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
            if value == "thinking" and time.monotonic() >= self._hold_until:
                self.deadline = time.monotonic() + 15
            elif value == "listening" and self.last_sound:
                self.deadline = time.monotonic() + self.config.follow_up
            if value != "speaking":
                self.interrupted = False

    async def play(self, pcm: PCM) -> None:
        if not self.request or self.interrupted:
            return
        if rms(pcm) > 0.001:
            self.last_sound = time.monotonic()
            if self._hold_until and not self._user_speaking:
                self._hold_until = 0.0
                self.deadline = self.last_sound + self.config.follow_up
        if time.monotonic() - self.last_sound < 0.15:
            await self.audio.play(pcm)

    async def capture(self, pcm: PCM) -> None:
        if self.config.settings.muted or not self.actual["speaker"]:
            return
        if self.audio.discontinuity and self.wake:
            await asyncio.to_thread(self.wake.reset)
        # Estimate post-AEC level over recent capture, not the first delayed pre-roll block.
        level = rms(pcm)
        self.level = max(level, self.level * 0.5 ** (len(pcm) / 16000))
        if self.wake:
            chunks = await asyncio.to_thread(self.wake.process, pcm)
        else:
            chunks = [(pcm, level > 0.02, False)]
        for chunk, speech, activated in chunks:
            if not self.request:
                # WakeLab marks its exact policy pre-roll as activated. Earlier idle PCM stays local.
                if not activated:
                    continue
                await self.activate("wake")
            if not self.source.offer(chunk, speech or (activated and not self.source.samples)):
                await self.end("uplink_overflow")
                return
            if self.media is None:
                continue
            now = time.monotonic()
            if speech and not self.speaking and (self.audio.playing() or self.agent == "speaking"):
                self.interrupted = self.agent == "speaking"
                await self.audio.silence()
            if self.source.live:
                if speech or self.audio.playing() or now - self.last_sound < 0.15:
                    self.deadline = now + self.config.follow_up
                elif self.speaking and self.agent == "thinking":
                    self.deadline = now + 15
            self.speaking = speech

    async def report(self, kind: str = "state", error: str = "") -> None:
        await self.send(
            kind,
            **({"name": self.config.name} if kind == "hello" else {}),
            microphones=self.inputs,
            speakers=self.outputs,
            settings=asdict(self.config.settings),
            revision=self.config.revision,
            actual=self.actual,
            error=error or self.error,
        )

    async def refresh(self, *, force: bool = False) -> None:
        if self.request:
            return
        inputs, outputs = await asyncio.to_thread(snapshots, self.log)
        self.inputs, self.outputs = describe(inputs), describe(outputs)
        preferred = self.config.settings
        mic = choose(inputs, preferred.microphone, preferred.microphone_fallback)
        speaker = choose(outputs, preferred.speaker, preferred.speaker_fallback)
        updated = replace(preferred, microphone=preferred.microphone or mic, speaker=preferred.speaker or speaker)
        if updated != preferred:
            self.config.save(updated, self.config.revision)
        route = {"microphone": mic, "speaker": speaker}
        self.error = "" if mic and speaker else "audio unavailable"
        if not force and route == self.actual:
            return
        await self.end("route_changed")
        await self.audio.close()
        self.audio = Audio(self.log, replace(updated, microphone=mic, speaker=speaker))
        try:
            await self.audio.start()
        except (DevicelabError, OSError, RuntimeError) as exc:
            await self.audio.close()
            self.actual = {"microphone": "", "speaker": ""}
            self.error = f"audio startup failed: {type(exc).__name__}"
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
                        if self.request:
                            await self.end("muted" if new.muted else "settings_changed")
                        await self.refresh(force=True)
        await self.report(error=error)

    async def receive(self, message: dict[str, Any]) -> None:
        kind = message["type"]
        if kind == "configure":
            await self.configure(message)
        elif kind == "start" and not self.request:
            await self.activate("manual")
        elif self.request and message.get("id") == self.request:
            if kind in ("stop", "deny"):
                await self.end("remote_stop" if kind == "stop" else "denied", notify=False)
            elif kind == "grant" and self.media is None:
                url = endpoint(message["url"])
                self.deadline = time.monotonic() + ADMISSION_SECONDS

                request = self.request

                def admitted() -> None:
                    self.deadline = time.monotonic() + 30

                def user_speech(speaking: bool) -> None:
                    if self.request == request:
                        self._user_speech(speaking)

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
                            user_speech=user_speech,
                        )

                self.media = asyncio.create_task(run_media())

    async def run(self, commands: asyncio.Queue[str], manual: bool) -> None:
        next_refresh = time.monotonic() + 60
        pending: set[asyncio.Task[Any]] = set()
        try:
            await self.refresh()
            await self.report("hello")
            self.log.info("device_online")
            if manual:
                await self.activate("manual")
            control = asyncio.create_task(self.ws.receive_json())
            command = asyncio.create_task(commands.get())
            capture: asyncio.Task[PCM] | None = None
            while True:
                previous = self.audio
                pending = {control, command}
                if self.actual["microphone"]:
                    if capture is None:
                        capture = asyncio.create_task(self.audio.read())
                    pending.add(capture)
                if self.media:
                    pending.add(self.media)
                timeout = max(0.0, (self._expires() if self.request else next_refresh) - time.monotonic())
                done, _ = await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if not self.request and time.monotonic() >= next_refresh:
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
                    if command.result() == "stop":
                        await self.end("local_stop")
                    else:
                        await self.activate("manual")
                    command = asyncio.create_task(commands.get())
                    pending.add(command)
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
                        await self.end("capture_failed")
                        await self.audio.close()
                        self.actual = {"microphone": "", "speaker": ""}
                        self.error = f"capture failed: {reason}"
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
        finally:
            for task in pending:
                task.cancel()
            try:
                await self.end("session_closed", notify=False)
            finally:
                await asyncio.gather(*pending, return_exceptions=True)
                await self.audio.close()
