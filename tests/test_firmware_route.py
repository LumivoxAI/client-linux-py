from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock, AsyncMock

import numpy as np
import pytest
from lumivox_devicelab import Xvf3800Session

from lumivox_client_linux import audio, firmware_route
from lumivox_client_linux.config import Config, Settings, XvfPreference

type Route = tuple[Config, Mock, Mock, Mock]


def _snapshot(**changes: object) -> SimpleNamespace:
    fields: dict[str, object] = dict(
        unit_id="unit",
        profile_id="profile",
        sample_rate=16_000,
        channels=2,
        sample_format="S16LE",
        physical_mute=False,
        actual={},
        specs={"gain": SimpleNamespace(kind="int", minimum=0, maximum=3)},
    )
    fields.update(changes)
    return SimpleNamespace(**fields)


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Route:
    config = Config.load(tmp_path / "client.toml")
    config.settings = Settings(microphone="mic", speaker="speaker", aec=True)
    owner = Mock()
    owner.read.return_value = _snapshot()
    owner.apply.side_effect = lambda values: _snapshot(actual=dict(values))
    capture = Mock()
    capture.start = AsyncMock()
    capture.read = AsyncMock(return_value=np.array([1, 2], dtype="<i2"))
    capture.close = AsyncMock()
    monkeypatch.setattr(Xvf3800Session, "probe", Mock(return_value=owner))
    capture.factory = Mock(return_value=capture)
    monkeypatch.setattr(audio, "Audio", capture.factory)
    return config, owner, capture, Mock()


@pytest.mark.asyncio
async def test_verifies_both_channels_and_configured_route(route: Route) -> None:
    config, owner, capture, logger = route
    config.xvf[("unit", "profile")] = XvfPreference(channel=1, values={"gain": 2})
    owner.read.return_value = _snapshot(actual={"gain": 2})
    await firmware_route.verify_route(config, logger, "mic", "unit", "profile")
    assert [call.kwargs["channel"] for call in capture.factory.call_args_list] == [0, 1, 1]
    assert capture.factory.call_args.args[1].aec
    assert capture.close.await_count == 3
    owner.reset.assert_called_once()
    owner.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snapshot, message",
    [
        (_snapshot(unit_id="other"), "identity"),
        (_snapshot(channels=1), "format"),
        (_snapshot(physical_mute=None), "mute"),
    ],
)
async def test_rejects_bad_independent_probe_and_closes(route: Route, snapshot: SimpleNamespace, message: str) -> None:
    config, owner, _, logger = route
    owner.read.return_value = snapshot
    with pytest.raises(RuntimeError, match=message):
        await firmware_route.verify_route(config, logger, "mic", "unit", "profile")
    owner.close.assert_called_once()
    owner.reset.assert_not_called()


@pytest.mark.asyncio
async def test_capture_failure_resets_preferences_and_closes_owner(route: Route) -> None:
    config, owner, capture, logger = route
    config.xvf[("unit", "profile")] = XvfPreference(values={"gain": 2})
    owner.read.return_value = _snapshot(actual={"gain": 2})
    capture.start.side_effect = RuntimeError("capture failed")
    with pytest.raises(RuntimeError, match="capture failed"):
        await firmware_route.verify_route(config, logger, "mic", "unit", "profile")
    capture.close.assert_awaited_once()
    owner.reset.assert_called_once()
    owner.close.assert_called_once()


@pytest.mark.asyncio
async def test_preference_readback_failure_is_not_admitted(route: Route) -> None:
    config, owner, _, logger = route
    config.xvf[("unit", "profile")] = XvfPreference(values={"gain": 2})
    owner.read.side_effect = [_snapshot(), _snapshot(actual={"gain": 1})]
    with pytest.raises(RuntimeError, match="not confirmed|readback"):
        await firmware_route.verify_route(config, logger, "mic", "unit", "profile")
    owner.reset.assert_called_once()
    owner.close.assert_called_once()
