from __future__ import annotations

import sys
import time
import queue
import asyncio
import threading
from typing import TypeAlias
from dataclasses import replace
from importlib.metadata import version

import numpy as np
import numpy.typing as npt
from lumivox_devicelab import (
    SourceSpan,
    AudioFormat,
    DeviceError,
    CapturedChunk,
    PipelineError,
    CaptureHandler,
    DevicelabError,
    DeviceSnapshot,
    Xvf3800Session,
    PlaybackReceipt,
    ChannelSelection,
    EchoCancelMicrophone,
    SpeakerDeviceDiscovery,
    SpeakerPlaybackPipeline,
    MicrophoneCapturePipeline,
    MicrophoneDeviceDiscovery,
)
from lumivox_core.logger import Logger

from .xvf import check_capture
from .config import Settings

# Editable sources can advance to native code while the environment still has old metadata.
_device_version = tuple(map(int, version("lumivox-devicelab").split(".")[:2]))
if (
    _device_version < (0, 2)
    or "lumivox_devicelab._native" not in sys.modules
    or not hasattr(Xvf3800Session, "check_capture")
):
    raise ImportError("Native Devicelab with Xvf3800Session.check_capture required; use just wheel-install or rebuild")

PCM: TypeAlias = npt.NDArray[np.int16]
_AUDIO_FORMAT = AudioFormat(sample_rate=16_000, channels=1)
_CAPTURE_QUEUE_SIZE = 64


def snapshots(logger: Logger) -> tuple[DeviceSnapshot, DeviceSnapshot]:
    result = []
    for provider in (MicrophoneDeviceDiscovery, SpeakerDeviceDiscovery):
        try:
            result.append(provider(logger=logger).snapshot())
        except (DeviceError, OSError) as exc:
            logger.warning("audio_discovery_failed", provider=provider.__name__, reason=type(exc).__name__)
            result.append(DeviceSnapshot((), None))
    return result[0], result[1]


def describe(snapshot: DeviceSnapshot) -> list[dict[str, str]]:
    return [{"id": device.id, "name": device.name} for device in snapshot.devices]


def devices(logger: Logger) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    inputs, outputs = snapshots(logger)
    return describe(inputs), describe(outputs)


def choose(snapshot: DeviceSnapshot, preferred: str, fallback: bool) -> str:
    if preferred:
        if any(device.id == preferred for device in snapshot.devices):
            return preferred
        if not fallback:
            return ""
    if snapshot.default is not None:
        return snapshot.default.id
    return snapshot.devices[0].id if len(snapshot.devices) == 1 else ""


class CaptureError(RuntimeError):
    """Client-defined capture failure safe to display without device details."""


class _Handler(CaptureHandler):
    def __init__(self, *, array: bool = False) -> None:
        # At 32/48000, 120 ms of startup validation alone can queue 180 callbacks.
        self.chunks: queue.Queue[CapturedChunk | CaptureError] = queue.Queue(256 if array else _CAPTURE_QUEUE_SIZE)
        self.first = threading.Event()
        self._started = False
        self._overflowed = threading.Event()

    def on_chunk(self, chunk: CapturedChunk) -> None:
        if self._overflowed.is_set():
            return
        try:
            self.chunks.put_nowait(chunk)
            if not self._started:
                self._started = True
                self.first.set()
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
        self.chunks.put_nowait(CaptureError(message))
        self.first.set()

    def check_started(self) -> None:
        if self._overflowed.is_set():
            raise CaptureError("Microphone capture failed during startup")

    def on_stop(self, context: object, cause: BaseException | None) -> None:
        self._fail_closed("Microphone capture stopped unexpectedly" if cause is None else "Microphone capture failed")


class Audio:
    def __init__(
        self,
        logger: Logger,
        settings: Settings,
        *,
        array: Xvf3800Session | None = None,
        source_channels: int = 0,
        channel: int = 0,
    ) -> None:
        self._array = array
        self._selection = ChannelSelection(source_channels=source_channels, mapping=(channel,)) if array else None
        self._logger = logger
        self._settings = settings
        self._handler = _Handler(array=array is not None)
        self.discontinuity = False
        self.generation: int | None = None
        self.span: SourceSpan | None = None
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
            microphone = self._settings.microphone
            speaker = self._settings.speaker
            if microphone:
                if self._settings.aec and speaker:
                    self._aec = await asyncio.to_thread(
                        EchoCancelMicrophone,
                        logger=self._logger,
                        microphone_id=microphone,
                        speaker_id=speaker,
                        channel_selection=self._selection,
                        xvf_session=self._array,
                    )
                    await asyncio.to_thread(self._aec.start)
                    if not self._aec.status.ready:
                        raise RuntimeError("AEC did not become ready")
                    microphone = self._aec.device_id
                capture = await asyncio.to_thread(
                    MicrophoneCapturePipeline,
                    logger=self._logger,
                    handler=self._handler,
                    audio_format=_AUDIO_FORMAT,
                    device_id=microphone,
                    channel_selection=self._selection if self._aec is None else None,
                    xvf_session=self._array if self._aec is None else None,
                    stream_name="Lumivox assistant input",
                    media_role="Communication",
                )
                self._capture = capture
                await asyncio.to_thread(capture.start)
            if speaker:
                self._speaker = self._new_speaker()
                await asyncio.to_thread(self._speaker.start)
            if self._array is not None:
                if not await asyncio.to_thread(self._handler.first.wait, 2):
                    raise CaptureError("No microphone data during startup")
                self._handler.check_started()
                await check_capture(self._array)
                self._handler.check_started()
            self._started = True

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
            except queue.Empty:
                # Losing the AEC route can also stop delivery entirely.
                item = None
            if isinstance(item, CaptureError):
                raise item
            if self._aec is not None and not self._aec.status.ready:
                raise CaptureError("AEC route lost")
            if item is not None:
                break
        samples = item.samples
        self.discontinuity = self.generation is not None and (item.discontinuity or item.generation != self.generation)
        self.generation, self.span = item.generation, item.source
        if samples.dtype != np.dtype("<i2") or samples.ndim != 1 or not samples.flags.writeable:
            raise CaptureError("Devicelab returned PCM outside the mono S16LE contract")
        if not samples.size:
            raise CaptureError("Devicelab returned empty PCM")
        return samples

    async def play(self, pcm: PCM) -> PlaybackReceipt | None:
        if not self._started or self._closed:
            raise RuntimeError("Audio is not running")
        if not isinstance(pcm, np.ndarray) or pcm.dtype != np.dtype("<i2") or pcm.ndim != 1 or pcm.size == 0:
            raise ValueError("Playback requires nonempty mono S16LE PCM")
        async with self._lock:
            speaker = self._speaker
            if speaker is None:
                if not self._settings.speaker:
                    return None
                speaker = self._new_speaker()
                await asyncio.to_thread(speaker.start)
                self._speaker = speaker
        try:
            receipt = await asyncio.to_thread(speaker.submit_tracked, pcm)
        except PipelineError:
            if self._speaker is speaker:
                raise
            return None
        if self._speaker is not speaker:
            return None
        self._play_until = max(time.monotonic(), self._play_until) + pcm.size / 16_000
        return receipt

    def progress(self, receipt: PlaybackReceipt, offset: int) -> asyncio.Task[tuple[int | None, str | None]]:
        # Bind the instance before yielding: a replacement can reuse the same native generation.
        speaker = self._speaker

        async def watch() -> tuple[int | None, str | None]:
            deadline = time.monotonic() + 1.0
            while speaker is not None and self._speaker is speaker:
                try:
                    state = await asyncio.to_thread(speaker.timing)
                except (DevicelabError, RuntimeError):
                    return None, "timing_unavailable"
                if self._speaker is not speaker or state.generation != receipt.generation or state.cancelled:
                    break
                if state.gaps:
                    return None, "playback_gap"
                if state.estimated is not None and state.estimated > receipt.start_frame + offset:
                    return state.sampled_ns, None
                if time.monotonic() >= deadline:
                    return None, "progress_unavailable"
                await asyncio.sleep(0.005)
            return None, "interrupted"

        return asyncio.create_task(watch())

    def playback_seconds(self) -> float:
        """Estimate audio duration currently queued for playback."""
        return max(0.0, self._play_until - time.monotonic()) if self._speaker is not None else 0.0

    async def volume(self, settings: Settings) -> None:
        async with self._lock:
            if self._speaker:
                await asyncio.to_thread(self._speaker.set_volume, settings.volume)
            self._settings = replace(self._settings, volume=settings.volume)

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
            self._handler.chunks.put_nowait(CaptureError("Audio closed"))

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
