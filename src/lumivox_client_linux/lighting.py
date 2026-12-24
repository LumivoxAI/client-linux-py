"""One latest-wins LED writer per selected USB session."""

import math
import asyncio
from typing import Any
from dataclasses import asdict
from collections.abc import Callable

from lumivox_devicelab import Xvf3800Error, Xvf3800Session

from .ring import PERIOD, DURATION, Frame, render
from .config import LightingPreference

_ZONES = 12


def _envelope(previous: float, rms: float, samples: int) -> float:
    # 150 ms attack and 400 ms release, independent of the 16 kHz capture quantum.
    value = min(1.0, math.sqrt(rms / 0.12))
    time_constant = 2400 if value > previous else 6400
    return value + (previous - value) * math.exp(-samples / time_constant)


class Lighting:
    def __init__(self, owner: Xvf3800Session, pref: LightingPreference, muted: bool) -> None:
        self.owner = owner
        self.preference = pref
        self.muted = muted
        self._mute_retry = True
        self.actual = "unknown"
        self.error = ""
        self.rejected = False
        self.dirty = False
        self.task: asyncio.Task[None] | None = None
        self._target: tuple[str, Frame, int] | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._drain: asyncio.TimerHandle | None = None
        self._active = self._ready = self._local = self._remote = self._waiting = False
        self._mic = self._speaker = 0.0
        self._mode = ""
        self._step = 0
        self._previous: tuple[int, ...] = ()
        self._update()

    def fields(self) -> dict[str, Any]:
        self.dirty = False
        return dict(**asdict(self.preference), actual=self.actual, error="rejected" if self.rejected else self.error)

    def configure(self, pref: LightingPreference) -> None:
        self.preference = pref
        self._mute_retry = True
        self._update(force=True)

    def physical_mute(self, muted: bool) -> None:
        if self.muted != muted:
            self.muted = muted
            self._mute_retry = True
            self.stop()
        elif not muted and self.error == "muted" and self._mute_retry:
            # A brief hardware mute can fall entirely between two observations.
            self._mute_retry = False
            self._update(force=True)

    def start(self, wake: bool) -> None:
        self._active = True
        self._previous = ()
        self._update("wake" if wake else "off")

    def admitted(self) -> None:
        self._ready = True
        if self._mode != "wake":
            self._update()

    def microphone(self, rms: float, samples: int) -> None:
        if self.preference.enabled and self._active:
            self._mic = _envelope(self._mic, rms, samples)

    def speech(self, speaking: bool, *, remote: bool = False) -> None:
        if speaking == (self._remote if remote else self._local):
            return
        if remote:
            self._remote = speaking
        else:
            self._local = speaking
        self._waiting = not speaking
        self._update()

    def agent(self, state: str) -> None:
        self._waiting = state != "listening" and self._drain is None
        if self._mode != "wake" or self._waiting:
            self._update()

    def playback(self, remaining: Callable[[], float], rms: float, samples: int) -> None:
        if not self._active:
            return
        if self.preference.enabled:
            self._speaker = _envelope(self._speaker, rms, samples)
        if self._drain is None and rms > 0.001:
            self._waiting = False
            self._check_drain(remaining)
            self._update()

    def _check_drain(self, remaining: Callable[[], float]) -> None:
        delay = remaining()
        if delay > 0:
            # Bridge ordinary packet jitter between adjacent 10 ms frames.
            self._drain = asyncio.get_running_loop().call_later(delay + 0.04, self._check_drain, remaining)
        else:
            self.cut()

    def _cancel_drain(self) -> None:
        if self._drain is not None:
            self._drain.cancel()
            self._drain = None
        self._speaker = 0.0

    def cut(self) -> None:
        self._cancel_drain()
        self._update()

    def stop(self, ending: str = "off") -> None:
        self._active = self._ready = self._local = self._remote = self._waiting = False
        self._mic = 0.0
        self._cancel_drain()
        if self.error or self.muted or not self.preference.enabled:
            ending = "off"
        if ending == "fade" and (not self._previous or self._mode == "off"):
            ending = "off"
        self._update(ending, force=self.muted or self._target is None)

    def _ordinary(self) -> str:
        if not self._active:
            return "off"
        if self._drain is not None:
            return "speaking"
        if self._local or self._remote:
            return "input"
        if self._waiting:
            return "waiting"
        return "ready" if self._ready else "off"

    def _update(self, mode: str = "", *, force: bool = False) -> None:
        mode = (mode or self._ordinary()) if self.preference.enabled and not self.muted else "off"
        if mode == self._mode and not force:
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._mode, self._step = mode, 0
        if self.muted or not hasattr(self.owner, "set_led"):
            self._target = None
            self.actual, self.error = "unknown", "muted" if self.muted else "unsupported"
            return
        self._frame(retry=force)

    def _tick(self) -> None:
        self._timer = None
        self._step += 1
        if self._step == DURATION.get(self._mode):
            self._update()
        else:
            self._frame()

    def _frame(self, *, retry: bool = False) -> None:
        mode = self._mode
        level = self._mic if mode == "input" else self._speaker
        frame = render(mode, self._step, level, _ZONES, self._previous)
        target = mode, frame, self.preference.brightness if mode != "off" else 0
        if target == self._target and not (retry and self.error):
            self._schedule()
            return
        self._target = target
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())

    def _schedule(self, elapsed: float = 0.0) -> None:
        if self._mode != "off" and self._timer is None and not self.error:
            self._timer = asyncio.get_running_loop().call_later(max(0, PERIOD - elapsed), self._tick)

    def _write(self, frame: Frame, brightness: int) -> None:
        if frame.effect == "off":
            self.owner.set_led("off")
        else:
            self.owner.set_led(frame.effect, colors=frame.colors, brightness=brightness)

    async def _run(self) -> None:
        while True:
            target = self._target
            if target is None:
                return
            mode, frame, brightness = target
            started = asyncio.get_running_loop().time()
            try:
                await asyncio.to_thread(self._write, frame, brightness)
            except Xvf3800Error as exc:
                if self._target is None:
                    return
                if self._target != target and exc.code != "muted":
                    continue
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                actual, error = "unknown", exc.code
            else:
                if self._target != target:
                    continue
                self._mute_retry = True
                if mode not in ("fade", "error"):
                    self._previous = frame.colors * _ZONES if frame.effect == "solid" else frame.colors
                actual, error = "unknown" if mode in ("fade", "error") else mode, ""
            if (actual, error) != (self.actual, self.error):
                self.dirty = True
                self.actual, self.error = actual, error
            self._schedule(asyncio.get_running_loop().time() - started)
            return

    async def close(self) -> None:
        self.stop()
        if self.task is not None:
            try:
                await asyncio.shield(self.task)
            except asyncio.CancelledError:
                await self.task
                raise
