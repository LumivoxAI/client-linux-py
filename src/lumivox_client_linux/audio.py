from __future__ import annotations

import time
import queue
import asyncio
import threading
from typing import TypeAlias

import numpy as np
import numpy.typing as npt
from lumivox_devicelab import (
    AudioFormat,
    CapturedChunk,
    PipelineError,
    CaptureHandler,
    EchoCancelMicrophone,
    SpeakerDeviceDiscovery,
    SpeakerPlaybackPipeline,
    MicrophoneCapturePipeline,
    MicrophoneDeviceDiscovery,
)
from lumivox_core.logger import Logger

from .config import Settings

PCM: TypeAlias = npt.NDArray[np.int16]
_AUDIO_FORMAT = AudioFormat(sample_rate=16_000, channels=1)
_CAPTURE_QUEUE_SIZE = 64


def devices(logger: Logger) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    microphones = MicrophoneDeviceDiscovery(logger=logger).snapshot()
    speakers = SpeakerDeviceDiscovery(logger=logger).snapshot()
    return (
        [{"id": device.id, "name": device.name} for device in microphones.devices],
        [{"id": device.id, "name": device.name} for device in speakers.devices],
    )


class _Handler(CaptureHandler):
    def __init__(self) -> None:
        self.chunks: queue.Queue[tuple[PCM, bool] | BaseException] = queue.Queue(_CAPTURE_QUEUE_SIZE)
        self._started = False
        self._overflowed = threading.Event()

    def on_chunk(self, chunk: CapturedChunk) -> None:
        if self._overflowed.is_set():
            return
        boundary = self._started and chunk.discontinuity
        self._started = True
        try:
            self.chunks.put_nowait((chunk.samples, boundary))
        except queue.Full:
            self._fail_closed("Microphone capture queue overflow; audio continuity lost")

    def on_restart(self, context: object, cause: BaseException) -> None:
        self._fail_closed("Microphone restarted; audio continuity lost")

    def _fail_closed(self, message: str) -> None:
        if self._overflowed.is_set():
            return
        self._overflowed.set()
        while True:
            try:
                self.chunks.get_nowait()
            except queue.Empty:
                break
        self.chunks.put_nowait(RuntimeError(message))

    def on_stop(self, context: object, cause: BaseException | None) -> None:
        self._fail_closed("Microphone capture stopped unexpectedly" if cause is None else "Microphone capture failed")


class Audio:
    def __init__(self, logger: Logger, settings: Settings) -> None:
        self._logger = logger
        self._settings = settings
        self._handler = _Handler()
        self.discontinuity = False
        self._aec: EchoCancelMicrophone | None = None
        self._capture: MicrophoneCapturePipeline | None = None
        self._speaker: SpeakerPlaybackPipeline | None = None
        self._lock = asyncio.Lock()
        self._play_until = 0.0
        self._started = False
        self._closed = False

    async def start(self) -> None:
        async with self._lock:
            if self._started or self._closed:
                raise RuntimeError("Audio cannot be started in its current state")
            if not self._settings.microphone or not self._settings.speaker:
                raise ValueError("Microphone and speaker IDs must be selected")
            try:
                if self._settings.aec:
                    self._aec = EchoCancelMicrophone(
                        logger=self._logger,
                        microphone_id=self._settings.microphone,
                        speaker_id=self._settings.speaker,
                    )
                    await asyncio.to_thread(self._aec.start)
                    if not self._aec.status.ready:
                        raise RuntimeError(f"AEC did not become ready: {self._aec.status.error}")
                    input_id = self._aec.device_id
                else:
                    input_id = self._settings.microphone
                self._capture = MicrophoneCapturePipeline(
                    logger=self._logger,
                    handler=self._handler,
                    audio_format=_AUDIO_FORMAT,
                    device_id=input_id,
                    stream_name="Lumivox assistant input",
                    media_role="Communication",
                )
                self._speaker = self._new_speaker()
                await asyncio.to_thread(self._speaker.start)
                await asyncio.to_thread(self._capture.start)
                self._started = True
            except BaseException as error:
                try:
                    await self._stop_resources()
                except Exception as cleanup_error:
                    error.add_note(f"Audio startup cleanup failed: {cleanup_error}")
                raise

    def _new_speaker(self) -> SpeakerPlaybackPipeline:
        return SpeakerPlaybackPipeline(
            logger=self._logger,
            audio_format=_AUDIO_FORMAT,
            device_id=self._settings.speaker,
            stream_name="Lumivox assistant output",
            media_role="Communication",
            volume=self._settings.volume,
        )

    async def read(self) -> PCM:
        if not self._started or self._closed:
            raise RuntimeError("Audio is not running")
        while True:
            if self._closed:
                raise RuntimeError("Audio is closed")
            try:
                item = await asyncio.to_thread(self._handler.chunks.get, True, 0.2)
                break
            except queue.Empty:
                continue
        if isinstance(item, BaseException):
            raise RuntimeError("Microphone capture failed") from item
        samples, discontinuity = item
        if self._aec is not None and not self._aec.status.ready:
            raise RuntimeError("AEC route lost")
        self.discontinuity = discontinuity
        if samples.dtype != np.dtype("<i2") or samples.ndim != 1 or not samples.flags.writeable:
            raise RuntimeError("Devicelab returned PCM outside the mono S16LE contract")
        if not samples.size:
            raise RuntimeError("Devicelab returned empty PCM")
        return samples

    async def play(self, pcm: PCM) -> None:
        if not self._started or self._closed:
            raise RuntimeError("Audio is not running")
        if not isinstance(pcm, np.ndarray) or pcm.dtype != np.dtype("<i2") or pcm.ndim != 1 or pcm.size == 0:
            raise ValueError("Playback requires nonempty mono S16LE PCM")
        async with self._lock:
            speaker = self._speaker
            if speaker is None:
                speaker = self._new_speaker()
                await asyncio.to_thread(speaker.start)
                self._speaker = speaker
        try:
            await asyncio.to_thread(speaker.submit, pcm)
        except PipelineError:
            if self._speaker is speaker:
                raise
        if self._speaker is speaker:
            self._play_until = max(time.monotonic(), self._play_until) + pcm.size / 16_000

    async def volume(self, settings: Settings) -> None:
        async with self._lock:
            if self._speaker:
                await asyncio.to_thread(self._speaker.set_volume, settings.volume)
            self._settings = settings

    def playing(self) -> bool:
        return self._speaker is not None and time.monotonic() < self._play_until

    async def silence(self) -> None:
        async with self._lock:
            speaker, self._speaker = self._speaker, None
            self._play_until = 0.0
            if speaker is not None:
                await asyncio.to_thread(speaker.stop, immediate=True)

    async def close(self) -> None:
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            await self._stop_resources()
            while True:
                try:
                    self._handler.chunks.get_nowait()
                except queue.Empty:
                    break
            self._handler.chunks.put_nowait(RuntimeError("Audio closed"))

    async def _stop_resources(self) -> None:
        capture, self._capture = self._capture, None
        speaker, self._speaker = self._speaker, None
        aec, self._aec = self._aec, None
        failures: list[Exception] = []
        if capture is not None:
            try:
                await asyncio.to_thread(capture.stop, immediate=True)
            except Exception as error:
                failures.append(error)
        if speaker is not None:
            try:
                await asyncio.to_thread(speaker.stop, immediate=True)
            except Exception as error:
                failures.append(error)
        if aec is not None:
            try:
                await asyncio.to_thread(aec.stop)
            except Exception as error:
                failures.append(error)
        self._started = False
        if failures:
            primary = failures[0]
            for secondary in failures[1:]:
                primary.add_note(f"Additional audio cleanup failure: {secondary}")
            raise primary
