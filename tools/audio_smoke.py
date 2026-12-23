from __future__ import annotations

import os
import math
import asyncio
import argparse

import numpy as np
from lumivox_core.logger import LoggingConfig, get_logger, configure_logging

from lumivox_client_linux.audio import PCM, Audio, devices
from lumivox_client_linux.config import Settings


def tone(frequency: float, seconds: float, phase: float = 0.0) -> PCM:
    frames = np.arange(round(16_000 * seconds), dtype=np.float64)
    wave = np.sin((2.0 * math.pi * frequency * frames / 16_000.0) + phase)
    return np.asarray(np.round(wave * 4_000), dtype="<i2")


async def run(microphone: str, speaker: str) -> None:
    configure_logging(LoggingConfig(application="lumivox-audio-smoke"))
    logger = get_logger(component="audio-smoke")
    microphones, speakers = devices(logger)
    if microphone not in {device["id"] for device in microphones}:
        raise RuntimeError(f"Private microphone ID not discovered: {microphone}")
    if speaker not in {device["id"] for device in speakers}:
        raise RuntimeError(f"Private speaker ID not discovered: {speaker}")
    print(f"Discovered {len(microphones)} microphone(s) and {len(speakers)} speaker(s)")
    settings = Settings(microphone=microphone, speaker=speaker, muted=False, volume=1.0, aec=True)
    audio = Audio(logger, settings)
    await audio.start()
    try:
        print("Capture active; reading two bounded chunks")
        for _ in range(2):
            captured = await asyncio.wait_for(audio.read(), timeout=5.0)
            print(f"captured {captured.size} mono frames")
        print("Submitting synthetic tones with phase changes")
        await audio.play(tone(440.0, 0.12))
        await audio.play(tone(660.0, 0.12, math.pi / 3.0))
        print(f"local playback drain pending: {audio.playing()}")
        await audio.silence()
        assert not audio.playing(), "silence() did not flush local playback"
        print("Immediate silence flush succeeded")
        # A long submit must still be backpressured when interrupted.
        blocked = asyncio.create_task(audio.play(tone(330.0, 5.0)))
        await asyncio.sleep(0.2)
        assert not blocked.done(), "playback did not apply backpressure"
        await asyncio.wait_for(audio.silence(), 3)
        assert not await asyncio.wait_for(blocked, 2), "cancelled submission counted as playback"
        assert not audio.playing()
        assert await audio.play(tone(880.0, 0.1)), "new playback failed after cancellation"
        print("Interrupted long submission and restarted playback")
    finally:
        await audio.close()
    print("Audio and AEC stopped cleanly")


def main() -> None:
    parser = argparse.ArgumentParser(description="Exercise Audio against a private PipeWire session")
    parser.add_argument("--microphone", required=True, help="ID from the private PipeWire capture null sink")
    parser.add_argument("--speaker", required=True, help="ID from the private PipeWire playback null sink")
    args = parser.parse_args()
    runtime_dir = os.environ.get("PIPEWIRE_RUNTIME_DIR")
    if not runtime_dir or os.environ.get("LUMIVOX_ISOLATED_PIPEWIRE") != "1":
        parser.error("set PIPEWIRE_RUNTIME_DIR to the isolated PipeWire runtime (never use hardware)")
    from lumivox_core.logger import shutdown_logging

    try:
        asyncio.run(run(args.microphone, args.speaker))
    finally:
        shutdown_logging()


if __name__ == "__main__":
    main()
