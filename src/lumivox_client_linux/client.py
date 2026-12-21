"""One control connection owns all media and activation state."""

import time
import random
import asyncio
from uuid import uuid4
from typing import Any
from dataclasses import asdict, replace

import numpy as np
import aiohttp
from numpy.typing import NDArray
from lumivox_devicelab import DevicelabError
from lumivox_core.logger import Logger

from .rtc import converse
from .wake import Wake
from .audio import Audio, devices
from .config import Config, Settings, endpoint
from .uplink import Uplink

type PCM = NDArray[np.int16]


def rms(samples: PCM) -> float:
    x = samples.astype(np.float32)
    return float(np.sqrt(np.mean(x * x))) / 32768


class Session:
    def __init__(self, config: Config, logger: Logger, ws: aiohttp.ClientWebSocketResponse, wake: Wake | None) -> None:
        self.config = config
        self.log = logger
        self.ws = ws
        self.wake = wake
        self.audio = Audio(logger, config.settings)
        self.request = ""
        self.media: asyncio.Task[None] | None = None
        self.source = Uplink()
        self.deadline = 0.0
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
        if self.request or self.config.settings.muted:
            return
        self.request = str(uuid4())
        self.deadline = time.monotonic() + 5
        await self.send("activate", id=self.request, mode=mode, level=self.level)

    async def end(self, notify: bool = True) -> None:
        previous, self.request = self.request, ""
        if self.media:
            self.media.cancel()
            await self.audio.silence()
            (result,) = await asyncio.gather(self.media, return_exceptions=True)
            if isinstance(result, Exception):
                self.log.warning("media_failed", reason=type(result).__name__)
            self.media = None
        self.source = Uplink()
        self.agent = ""
        self.level = self.last_sound = 0.0
        self.interrupted = self.speaking = False
        if self.wake:
            await asyncio.to_thread(self.wake.reset)
        if previous and notify:
            await self.send("end", id=previous)

    def state(self, value: str) -> None:
        if value != self.agent:
            self.agent = value
            if value == "thinking":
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
        if time.monotonic() - self.last_sound < 0.15:
            await self.audio.play(pcm)

    async def capture(self, pcm: PCM) -> None:
        if self.config.settings.muted:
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
                await self.end()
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

    async def configure(self, message: dict[str, Any]) -> None:
        revision = message["revision"]
        old = self.config.settings
        error = ""
        try:
            raw = message["settings"]
            if type(revision) is not int or revision < self.config.revision or raw.keys() != asdict(old).keys():
                raise ValueError
            new = Settings(**raw)
            if not any(d["id"] == new.microphone for d in self.inputs) or not any(
                d["id"] == new.speaker for d in self.outputs
            ):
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
            elif new != old:
                await self.end()
                await self.audio.close()
                self.audio = Audio(self.log, new)
                try:
                    await self.audio.start()
                    self.config.save(new, revision)
                except (DevicelabError, OSError, RuntimeError, TimeoutError):
                    await self.audio.close()
                    self.audio = Audio(self.log, old)
                    await self.audio.start()
                    error = "cannot apply settings"
            elif revision != self.config.revision:
                self.config.save(new, revision)
        await self.send("state", settings=asdict(self.config.settings), revision=self.config.revision, error=error)

    async def receive(self, message: dict[str, Any]) -> None:
        kind = message["type"]
        if kind == "configure":
            await self.configure(message)
        elif self.request and message.get("id") == self.request:
            if kind in ("stop", "deny"):
                await self.end(False)
            elif kind == "grant" and self.media is None:
                url = endpoint(message["url"])
                self.deadline = time.monotonic() + 30
                self.media = asyncio.create_task(converse(url, message["token"], self.source, self.play, self.state))

    async def run(self, commands: asyncio.Queue[str], manual: bool) -> None:
        self.inputs, self.outputs = await asyncio.to_thread(devices, self.log)
        cfg = self.config
        pending: set[asyncio.Task[Any]] = set()
        try:
            await self.audio.start()
            await self.send(
                "hello",
                name=cfg.name,
                microphones=self.inputs,
                speakers=self.outputs,
                settings=asdict(cfg.settings),
                revision=cfg.revision,
            )
            self.log.info("device_online")
            if manual:
                await self.activate("manual")
            control = asyncio.create_task(self.ws.receive_json())
            command = asyncio.create_task(commands.get())
            capture = asyncio.create_task(self.audio.read())
            while True:
                pending = {control, command, capture}
                if self.media:
                    pending.add(self.media)
                timeout = max(0.0, self.deadline - time.monotonic()) if self.request else None
                done, _ = await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if self.request and self.media in done:
                    await self.end()
                elif self.request and time.monotonic() >= self.deadline:
                    if self.source.live and (self.speaking or self.audio.playing()):
                        self.deadline = time.monotonic() + self.config.follow_up
                    else:
                        await self.end()
                if control in done:
                    message = control.result()
                    if not isinstance(message, dict):
                        raise ValueError("Invalid control frame")
                    previous = self.audio
                    await self.receive(message)
                    if self.audio is not previous:
                        capture.cancel()
                        await asyncio.gather(capture, return_exceptions=True)
                        capture = asyncio.create_task(self.audio.read())
                        pending.add(capture)
                    control = asyncio.create_task(self.ws.receive_json())
                    pending.add(control)
                if command in done:
                    if command.result() == "stop":
                        await self.end()
                    else:
                        await self.activate("manual")
                    command = asyncio.create_task(commands.get())
                    pending.add(command)
                if capture in done:
                    await self.capture(capture.result())
                    capture = asyncio.create_task(self.audio.read())
        finally:
            for task in pending:
                task.cancel()
            try:
                await self.end(False)
            finally:
                await asyncio.gather(*pending, return_exceptions=True)
                await self.audio.close()


async def connect(config: Config, logger: Logger, token: str, commands: asyncio.Queue[str], manual: bool) -> None:
    wake = Wake.from_config(config.wake) if config.wake is not None else None
    url = f"{config.url}/v1/devices/{config.device_id}"
    delay = 1.0
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            while True:
                started = time.monotonic()
                try:
                    async with client.ws_connect(
                        url, headers={"Authorization": f"Bearer {token}"}, heartbeat=10, max_msg_size=65536
                    ) as ws:
                        while not commands.empty():
                            commands.get_nowait()
                        session = Session(config, logger, ws, wake)
                        initial, manual = manual, False
                        await session.run(commands, initial)
                except (
                    aiohttp.ClientError,
                    OSError,
                    TimeoutError,
                    DevicelabError,
                    RuntimeError,
                    ValueError,
                    TypeError,
                    KeyError,
                ) as exc:
                    logger.warning("device_disconnected", reason=type(exc).__name__)
                if time.monotonic() - started > 30:
                    delay = 1.0
                await asyncio.sleep(random.uniform(delay / 2, delay))
                delay = min(delay * 2, 30)
    finally:
        if wake:
            wake.close()
