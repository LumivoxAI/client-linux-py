"""One selected physical array per control connection; never issue USB work from capture."""

import time
import asyncio
from typing import Any
from collections.abc import Callable

from lumivox_devicelab import Xvf3800Error, Xvf3800Session, Xvf3800Snapshot, Xvf3800Observation
from lumivox_core.logger import Logger

from .config import Config, XvfPreference, LightingPreference
from .lighting import Lighting

type Direction = tuple[float, dict[str, Any]]
type Observation = tuple[Xvf3800Observation, Direction | None]


def _direction(owner: Xvf3800Session) -> Direction | None:
    # Earlier 0.2.0 wheels advertise doa but have no direction reader.
    if not hasattr(owner, "direction"):
        return None
    try:
        sample = owner.direction()
    except Xvf3800Error:
        return None
    if sample is None:
        return None
    return time.monotonic(), dict(
        angle_deg=sample.angle_deg,
        speech=sample.speech,
        azimuth_deg=sample.azimuth_deg,
        energy=sample.energy,
    )


async def _worker[T](call: Callable[[], T]) -> T:
    # Cancellation must not race a still-running USB operation with reset/close.
    task = asyncio.create_task(asyncio.to_thread(call))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def check_capture(owner: Xvf3800Session) -> None:
    await _worker(owner.check_capture)


def _validate(pref: XvfPreference, snapshot: Xvf3800Snapshot) -> None:
    if pref.channel is not None and pref.channel >= snapshot.channels:
        raise ValueError("Unavailable channel")
    for key, value in pref.values.items():
        spec = snapshot.specs.get(key)
        if spec is None:
            raise ValueError("Unavailable control")
        if spec.kind == "bool" and type(value) is bool:
            continue
        if spec.kind == "enum" and isinstance(value, str) and value in spec.choices:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError("Invalid control type")
        if (spec.kind == "int" and type(value) is int) or spec.kind == "float":
            if spec.minimum is not None and spec.maximum is not None and spec.minimum <= value <= spec.maximum:
                continue
        raise ValueError("Invalid control value")


class Array:
    def __init__(self, config: Config, logger: Logger) -> None:
        self.config = config
        self.log = logger
        self.owner: Xvf3800Session | None = None
        self.snapshot: Xvf3800Snapshot | None = None
        self.microphone = ""
        self.error = ""
        self.preference = XvfPreference()
        self._changed = False
        self.observation: Xvf3800Observation | None = None
        self.lighting: Lighting | None = None

    @property
    def channel(self) -> int:
        return self.preference.channel or 0

    @property
    def muted(self) -> bool:
        status = self.observation or self.snapshot
        return status is not None and status.physical_mute is True

    def fields(self, active: bool) -> dict[str, Any]:
        if not self.microphone:
            return {}
        state: dict[str, Any] = dict(microphone=self.microphone, error=self.error)
        snap = self.snapshot
        if snap is not None:
            status = self.observation or snap
            state.update(
                unit=snap.unit_id,
                profile=snap.profile_id,
                firmware=snap.firmware,
                sample_rate=snap.sample_rate,
                channels=snap.channels,
                sample_format=snap.sample_format,
                revision=self.preference.revision,
                channel=self.preference.channel,
                values=self.preference.values,
                actual_channel=self.channel if active else None,
                actual=snap.actual,
                specs={
                    k: dict(kind=s.kind, minimum=s.minimum, maximum=s.maximum, choices=s.choices)
                    for k, s in snap.specs.items()
                },
                physical_mute=status.physical_mute,
                buttons=status.buttons,
                led=snap.led,
                doa=snap.doa,
            )
            if snap.led and self.lighting is not None:
                state["lighting"] = self.lighting.fields()
        return {"xvf": state}

    def accept(self, message: dict[str, Any]) -> bool:
        snap = self.snapshot
        if (
            snap is None
            or self.owner is None
            or (message.get("microphone"), message.get("unit"), message.get("profile"))
            != (self.microphone, snap.unit_id, snap.profile_id)
        ):
            return False
        try:
            if message.get("type") == "xvf_lighting":
                light = self.lighting
                if not snap.led or light is None:
                    return False
                setting = LightingPreference(message["revision"], message["enabled"], message["brightness"])
                if setting.revision <= light.preference.revision:
                    return False
                self.config.save_lighting((snap.unit_id, snap.profile_id), setting)
                light.configure(setting)
                return True
            pref = XvfPreference(message["revision"], message["channel"], message["values"])
            if pref.revision <= self.preference.revision:
                return False
            _validate(pref, snap)
            self.config.save_xvf((snap.unit_id, snap.profile_id), pref)
        except (KeyError, ValueError, OSError):
            return False
        self.preference = pref
        return True

    def _probe(self) -> Xvf3800Session | None:
        self.owner = Xvf3800Session.probe(logger=self.log, device_id=self.microphone)
        return self.owner

    async def select(self, preferred: str, mic: str) -> None:
        if self.microphone and (
            self.microphone != preferred or self.microphone != mic or self.owner is None or self.error
        ):
            await self.close()
        if self.owner is not None or not preferred or (mic and mic != preferred):
            return
        if not mic:
            if preferred in self.config.bindings:
                self.microphone, self.error = preferred, "disconnected"
            return
        self.microphone = preferred
        try:
            owner = await _worker(self._probe)
            bound = self.config.bindings.get(preferred)
            if owner is None:
                if bound is not None:
                    self.error = "disconnected"
                else:
                    self.microphone = ""
                return
            snap = await _worker(owner.read)
            if bound and bound != snap.unit_id:
                self.error = "ambiguous"
                return
            self.config.bind_xvf(preferred, snap.unit_id)
            self.snapshot = snap
            self.preference = self.config.xvf.get((snap.unit_id, snap.profile_id), XvfPreference())
            await self.apply()
            if self.snapshot is not None and self.snapshot.led:
                lighting = self.config.lighting.get((snap.unit_id, snap.profile_id), LightingPreference())
                self.lighting = Lighting(owner, lighting, self.muted)
        except Xvf3800Error as exc:
            self.error = exc.code
            if preferred not in self.config.bindings and exc.code != "disconnected":
                try:
                    self.config.bind_xvf(preferred, "")
                except OSError:
                    self.error = "io"
        except OSError:
            self.error = "io"

    async def apply(self) -> None:
        owner, snap = self.owner, self.snapshot
        if owner is None or snap is None:
            return
        self.error = ""
        try:
            _validate(self.preference, snap)
            if self.preference.values or self._changed:
                self._changed = True
                self.snapshot = await _worker(lambda: owner.apply(self.preference.values))
                self._changed = bool(self.preference.values)
                self.observation = None
                if self.lighting is not None:
                    self.lighting.physical_mute(self.muted)
        except ValueError:
            self.error = "invalid"
        except Xvf3800Error as exc:
            self.error = exc.code
            try:
                self.snapshot = await _worker(owner.read)
                self.observation = None
            except Xvf3800Error:
                self.snapshot = None

    async def observe(self, *, direction: bool) -> Observation:
        owner = self.owner
        assert owner is not None and self.snapshot is not None
        await asyncio.sleep(1)
        await check_capture(owner)
        status = await _worker(owner.observe)
        if direction and self.snapshot.doa and status.physical_mute is False and not self.config.settings.muted:
            return status, await _worker(lambda: _direction(owner))
        return status, None

    async def close(self, *, strict: bool = False) -> None:
        owner, self.owner = self.owner, None
        if owner is not None:
            try:
                if self.lighting is not None:
                    await self.lighting.close()
                    self.lighting = None
                if self._changed:
                    await _worker(owner.reset)
            except Xvf3800Error as exc:
                self.log.warning("xvf_restore_failed", reason=exc.code)
                if strict:
                    raise
            finally:
                await _worker(owner.close)
        self.snapshot = self.observation = None
        self._changed = False
        self.microphone = self.error = ""
        self.preference = XvfPreference()
