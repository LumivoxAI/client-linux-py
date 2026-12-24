"""Local-only route verification before clearing the firmware interlock."""

from dataclasses import replace

from lumivox_devicelab import Xvf3800Session, Xvf3800Snapshot
from lumivox_core.logger import Logger

from . import xvf, audio
from .config import Config, Settings, XvfPreference


def _check(snapshot: Xvf3800Snapshot, unit: str, profile: str) -> None:
    if (snapshot.unit_id, snapshot.profile_id) != (unit, profile):
        raise RuntimeError("Firmware route identity changed")
    if (snapshot.sample_rate, snapshot.channels, snapshot.sample_format) != (16_000, 2, "S16LE"):
        raise RuntimeError("Firmware route format changed")
    if snapshot.physical_mute is not False:
        raise RuntimeError("Hardware mute not explicitly off")


async def verify_route(config: Config, logger: Logger, microphone: str, unit: str, profile: str) -> None:
    owner = await xvf._worker(lambda: Xvf3800Session.probe(logger=logger, device_id=microphone))
    if owner is None:
        raise RuntimeError("Firmware route device disappeared")
    changed = False
    try:
        snapshot = await xvf._worker(owner.read)
        _check(snapshot, unit, profile)
        preference = config.xvf.get((unit, profile), XvfPreference())
        xvf._validate(preference, snapshot)
        if preference.values:
            changed = True
            applied = await xvf._worker(lambda: owner.apply(preference.values))
            _check(applied, unit, profile)
            observed = await xvf._worker(owner.read)
            _check(observed, unit, profile)
            # SDK verifies the encoded register values; floats may round on the device.
            if any(
                key not in applied.actual or observed.actual.get(key) != applied.actual[key]
                for key in preference.values
            ):
                raise RuntimeError("Firmware route preference readback failed")

        direct = Settings(microphone=microphone, aec=False, muted=config.settings.muted)
        selected = replace(config.settings, microphone=microphone)
        for settings, channel in ((direct, 0), (direct, 1), (selected, preference.channel or 0)):
            capture = audio.Audio(logger, settings, array=owner, source_channels=2, channel=channel)
            try:
                # Audio.start waits for the first chunk and checks ALSA health on the pinned generation.
                await capture.start()
                await capture.read()
            finally:
                await capture.close()
        _check(await xvf._worker(owner.read), unit, profile)
    finally:
        try:
            if changed:
                await xvf._worker(owner.reset)
        finally:
            await xvf._worker(owner.close)
