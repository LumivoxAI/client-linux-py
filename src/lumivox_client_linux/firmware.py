"""Process-local, single-use authorization and crash-safe XVF maintenance."""

from __future__ import annotations

import os
import re
import json
import time
import asyncio
from typing import TYPE_CHECKING, Any
from tempfile import NamedTemporaryFile
from dataclasses import asdict, replace, dataclass
from collections.abc import Callable

from lumivox_devicelab import Xvf3800Error, DevicelabError, Xvf3800Session, Xvf3800Snapshot
from lumivox_core.logger import Logger

from .xvf import Array, _worker
from .config import Config, identifier
from .firmware_route import verify_route

if TYPE_CHECKING:
    from lumivox_devicelab import Xvf3800FirmwarePlan

IMAGES = ("2.1.0-16k2", "2.1.1-16k2")


def permission(value: str) -> tuple[str, str]:
    unit, _, target = value.partition(":")
    if not re.fullmatch("[0-9a-f]{64}", unit) or target not in IMAGES:
        raise ValueError("Expected unit SHA256 and stereo target")
    return unit, target


@dataclass
class Status:
    unit: str = ""
    profile: str = ""
    microphone: str = ""
    current: str = ""
    target: str = ""
    id: str = ""
    phase: str = "idle"
    error: str = ""


class Firmware:
    def __init__(self, config: Config, allowed: tuple[str, str] | None = None) -> None:
        self.config = config
        self.allowed = allowed
        self.path = config.path.with_suffix(".firmware.json")
        self.status = Status()
        self.plan: Xvf3800FirmwarePlan | None = None
        self.expires = 0.0
        try:
            data = self.path.read_text()
        except FileNotFoundError:
            return
        self.allowed = None
        self.status = Status(phase="recovery", error="invalid_marker")
        try:
            from lumivox_devicelab import Xvf3800FirmwarePlan

            record = json.loads(data)
            plan = Xvf3800FirmwarePlan(**record["plan"])
            mic = record["microphone"]
            if not isinstance(mic, str) or config.bindings.get(mic) != plan.unit_id or not plan.unit_id:
                return
            if {plan.current_id, plan.target_id} != set(IMAGES) or not isinstance(plan.profile_id, str):
                return
            self.status = Status(
                plan.unit_id,
                plan.profile_id,
                mic,
                plan.current_id,
                plan.target_id,
                identifier(record["id"]),
                "recovery",
                "recovery_required",
            )
            self.plan = plan
        except (ImportError, ValueError, TypeError, KeyError):
            return

    @property
    def blocked(self) -> bool:
        return self.status.phase == "recovery"

    def invalidate(self, reason: str = "invalidated") -> None:
        if self.status.phase in ("checking", "ready"):
            self.fail(reason)

    def fail(self, reason: str) -> None:
        self.status.phase = "failed"
        self.status.error = reason
        self.plan = None
        self.expires = 0.0

    def fields(self, array: Array) -> dict[str, Any]:
        snap = array.snapshot
        s = self.status
        if s.phase in ("idle", "done", "failed") and snap and hasattr(Xvf3800Session, "firmware_preflight"):
            current = snap.firmware + "-16k2"
            if (snap.sample_rate, snap.channels, snap.sample_format) != (16000, 2, "S16LE") or current not in IMAGES:
                return {}
            identity = (snap.unit_id, snap.profile_id, array.microphone, current)
            if identity != (s.unit, s.profile, s.microphone, s.current):
                self.status = s = Status(*identity)
        elif s.phase == "idle":
            return {}
        return {"firmware": dict(asdict(s), flash_allowed=self.allowed == (s.unit, s.target or self._next()))}

    def _next(self) -> str:
        return IMAGES[1] if self.status.current == IMAGES[0] else IMAGES[0]

    def accepts(self, message: dict[str, Any], array: Array, actual: str) -> bool:
        s = self.status
        if message.keys() != {"type", "action", "unit", "profile", "microphone", "id", "target"}:
            return False
        try:
            identifier(message["id"])
        except ValueError:
            return False
        snap = array.snapshot
        return (
            snap is not None
            and array.owner is not None
            and not array.error
            and bool(actual)
            and (message["unit"], message["profile"], message["microphone"], message["target"])
            == (s.unit, s.profile, s.microphone, self._next())
            and (snap.unit_id, snap.profile_id, actual) == (s.unit, s.profile, s.microphone)
            and self.config.bindings.get(actual) == s.unit
            and self.config.settings.microphone == actual
            and (array.observation or snap).physical_mute is False
        )

    async def preflight(self, owner: Xvf3800Session) -> None:
        s = self.status
        try:
            plan = await _worker(lambda: owner.firmware_preflight(target_id=s.target))
        except Xvf3800Error as exc:
            self.fail(exc.code)
            return
        if (plan.unit_id, plan.profile_id, plan.current_id, plan.target_id) != (s.unit, s.profile, s.current, s.target):
            self.fail("ambiguous")
        elif plan.physical_mute is not False:
            self.fail("muted")
        else:
            self.plan = plan
            self.expires = time.monotonic() + 120
            s.phase = "ready"

    def consume(self, operation: str) -> bool:
        s = self.status
        if s.phase != "ready" or s.id != operation:
            return False
        if time.monotonic() >= self.expires:
            self.fail("expired")
            return False
        if self.allowed != (s.unit, s.target):
            self.fail("permission")
            return False
        self.allowed = None
        self.expires = 0.0
        s.phase = "preparing"
        return True

    def _sync_directory(self) -> None:
        fd = os.open(self.path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _arm(self) -> None:
        assert self.plan is not None
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete_on_close=False) as file:
            json.dump(dict(plan=asdict(self.plan), microphone=self.status.microphone, id=self.status.id), file)
            file.flush()
            os.fsync(file.fileno())
            os.link(file.name, self.path)
        self._sync_directory()

    def _clear(self) -> None:
        self.path.unlink()
        self._sync_directory()
        self.plan = None

    async def _verify(self, logger: Logger, mic: str, snap: Xvf3800Snapshot, *, recovery: bool) -> None:
        plan = self.plan
        assert plan is not None
        expected = {plan.target_profile_id: plan.target_id}
        if recovery:
            expected[plan.profile_id] = plan.current_id
        if (
            snap.unit_id != plan.unit_id
            or expected.get(snap.profile_id) != snap.firmware + "-16k2"
            or snap.physical_mute is not False
            or (snap.sample_rate, snap.channels, snap.sample_format) != (16000, 2, "S16LE")
        ):
            raise ValueError("Unexpected firmware result")
        await verify_route(self.config, logger, mic, plan.unit_id, snap.profile_id)
        if recovery and mic != self.config.settings.microphone:
            self.config.bind_xvf(mic, plan.unit_id)
            self.config.save(replace(self.config.settings, microphone=mic), self.config.revision)
        self._clear()
        self.status.current = expected[snap.profile_id]
        self.status.profile = snap.profile_id
        self.status.phase = "done"

    async def install(self, logger: Logger, progress: Callable[[str], None]) -> None:
        from lumivox_devicelab import Xvf3800Firmware

        s = self.status
        assert self.plan is not None and s.phase == "preparing"
        try:
            await asyncio.to_thread(self._arm)
            sdk = Xvf3800Firmware(logger=logger, device_id=s.microphone, unit_id=s.unit)
            try:
                snap = await asyncio.to_thread(sdk.install, plan=self.plan, progress=progress)
            except Xvf3800Error as exc:
                if exc.code == "recovery_required":
                    raise
                self._clear()
                self.fail(exc.code)
                return
            progress("restoring")
            await self._verify(logger, s.microphone, snap, recovery=False)
        except (DevicelabError, OSError, RuntimeError, ValueError, TypeError) as exc:
            s.phase = "recovery"
            s.error = "recovery_required"
            logger.warning("firmware_recovery_required", reason=type(exc).__name__)

    async def recover(self, logger: Logger, mic: str) -> None:
        from lumivox_devicelab import Xvf3800Firmware

        if (
            not self.blocked
            or self.plan is None
            or not mic
            or self.config.bindings.get(mic, self.status.unit) != self.status.unit
        ):
            raise ValueError("Missing or mismatched recovery state")
        sdk = Xvf3800Firmware(logger=logger, device_id=mic, unit_id=self.status.unit)
        plan = self.plan
        snap = await _worker(lambda: sdk.verify_recovery(plan=plan))
        await self._verify(logger, mic, snap, recovery=True)
