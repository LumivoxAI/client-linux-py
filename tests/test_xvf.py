import time
import asyncio
import threading
from uuid import uuid4
from types import SimpleNamespace
from typing import Any
from pathlib import Path
from dataclasses import asdict
from unittest.mock import Mock, AsyncMock, call

import numpy as np
import pytest
from lumivox_devicelab import (
    AudioDevice,
    Xvf3800Error,
    CapturedChunk,
    DeviceSnapshot,
    Xvf3800Session,
    Xvf3800Firmware,
    Xvf3800Observation,
    Xvf3800FirmwarePlan,
)

from lumivox_client_linux import xvf, audio, client, firmware
from lumivox_client_linux.ring import PERIOD, DURATION, render
from lumivox_client_linux.client import Session
from lumivox_client_linux.config import Config, Settings
from lumivox_client_linux.lighting import Lighting


def _devices(name: str) -> DeviceSnapshot:
    device = AudioDevice(name, name, True, ())
    return DeviceSnapshot((device,), device)


def _snapshot(**changes: Any) -> SimpleNamespace:
    fields: dict[str, Any] = dict(
        unit_id="unit",
        profile_id="stereo",
        channels=2,
        sample_rate=16000,
        sample_format="S16LE",
        firmware="2.1.0",
        actual={"route_0": "8:0"},
        physical_mute=None,
        buttons=(False,),
        led=False,
        doa=False,
        specs={"route_0": SimpleNamespace(kind="enum", minimum=None, maximum=None, choices=("8:0", "7:3"))},
    )
    return SimpleNamespace(**(fields | changes))


def _command(**changes: Any) -> dict[str, Any]:
    return (
        dict(
            type="xvf_configure",
            microphone="mic",
            unit="unit",
            profile="stereo",
            revision=1,
            channel=1,
            values={"route_0": "7:3"},
        )
        | changes
    )


def _emit(device: Mock, value: int) -> None:
    device.capture.call_args.kwargs["handler"].on_chunk(
        CapturedChunk(
            samples=np.full(11, value, dtype="<i2"),
            generation=0,
            captured_at_ns=0,
            running_time_ns=0,
            discontinuity=False,
        )
    )


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Mock:
    device = Mock()
    device.read.return_value = _snapshot()
    loop_thread = threading.get_ident()

    def apply(values: dict[str, Any]) -> SimpleNamespace:
        assert threading.get_ident() != loop_thread
        return _snapshot(actual=values or {"route_0": "8:0"})

    device.apply.side_effect = apply
    device.capture.return_value.start.side_effect = lambda: _emit(device, 1000)
    monkeypatch.setattr(Xvf3800Session, "probe", Mock(return_value=device))
    monkeypatch.setattr(Xvf3800Session, "is_candidate", Mock(return_value=True))
    monkeypatch.setattr(client, "snapshots", lambda logger: (_devices("mic"), _devices("pc")))
    monkeypatch.setattr(audio, "MicrophoneCapturePipeline", device.capture)
    monkeypatch.setattr(audio, "EchoCancelMicrophone", device.aec)
    monkeypatch.setattr(audio, "SpeakerPlaybackPipeline", Mock())
    return device


def _session(tmp_path: Path, aec: bool = True) -> Session:
    config = Config.load(tmp_path / "client.toml")
    config.save(Settings("mic", "pc", aec=aec), 10)
    return Session(config, Mock(), AsyncMock(), None)


_UNIT = "a" * 64
_OLD, _NEW = firmware.IMAGES
_PLAN = Xvf3800FirmwarePlan(_UNIT, _OLD, _NEW, "stereo", "port", "digest", False, "updated")


def _maintenance(**kwargs: Any) -> dict[str, Any]:
    return (
        dict(
            type="xvf_firmware",
            action="preflight",
            unit=_UNIT,
            microphone="mic",
            profile="stereo",
            id=str(uuid4()),
            target=_NEW,
        )
        | kwargs
    )


@pytest.fixture
def maintenance(tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch) -> tuple[Session, Mock]:
    session = _session(tmp_path, False)
    owner.read.return_value = _snapshot(unit_id=_UNIT, physical_mute=False)
    owner.firmware_preflight.return_value = _PLAN
    sdk = Mock()
    sdk.install.return_value = _snapshot(unit_id=_UNIT, physical_mute=False, profile_id="updated", firmware="2.1.1")
    monkeypatch.setattr(Xvf3800Firmware, "install", sdk.install)
    monkeypatch.setattr(Xvf3800Firmware, "verify_recovery", sdk.verify_recovery)
    return session, sdk


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["permission", "expired", "wrong_id", "wrong_unit", "extra", "busy", "invalidated"])
async def test_bound_confirmation(maintenance: tuple[Session, Mock], reason: str) -> None:
    session, sdk = maintenance
    fw = session.firmware
    if reason != "permission":
        fw.allowed = firmware.permission(f"{_UNIT}:{_NEW}")
    await session.refresh()
    await session.report("hello")
    message = _maintenance()
    await session.receive(message)
    assert fw.status.phase == "ready" and session.actual["microphone"] == "mic"
    if reason == "expired":
        fw.expires = time.monotonic() - 1
    elif reason == "wrong_id":
        message["id"] = str(uuid4())
    elif reason == "wrong_unit":
        message["unit"] = "b" * 64
    elif reason == "extra":
        message["path"] = "/tmp/image"
    elif reason == "busy":
        await session.activate("manual")
    elif reason == "invalidated":
        await session.receive(dict(type="configure", revision=11, settings=asdict(session.config.settings)))
    await session.receive(message | {"action": "flash"})
    assert session._install is None and not fw.path.exists()
    sdk.install.assert_not_called()
    if reason in ("permission", "expired", "invalidated"):
        assert fw.status.error == reason
    await session.audio.close()
    await session.array.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["image", "busy", "ambiguous", "recovery_required", "wrong_build", "pcm"])
async def test_upgrade_interlock(
    maintenance: tuple[Session, Mock], error: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, sdk = maintenance
    fw = session.firmware
    fw.allowed = (_UNIT, _NEW)
    await session.refresh()
    await session.report("hello")
    command = _maintenance()
    await session.receive(command)
    if error == "wrong_build":
        sdk.install.return_value = _snapshot(unit_id="other", physical_mute=False)
    elif error == "pcm":
        monkeypatch.setattr(firmware, "verify_route", AsyncMock(side_effect=RuntimeError("no PCM")))
    else:
        sdk.install.side_effect = Xvf3800Error(error, "private path")
    await session.receive(command | {"action": "flash"})
    assert session._install is not None
    await session._install
    assert session.firmware.allowed is None and sdk.install.call_count == 1
    if error in ("image", "busy", "ambiguous"):
        assert fw.status.error == error and not fw.path.exists()
        return
    assert fw.blocked and fw.path.stat().st_mode & 0o777 == 0o600
    resumed = Session(Config.load(session.config.path), Mock(), AsyncMock(), None)
    await resumed.refresh()
    await resumed.receive({"type": "start"})
    assert resumed.firmware.blocked and not resumed.request and not resumed.actual["microphone"]
    sdk.verify_recovery.return_value = _snapshot(unit_id="other")
    with pytest.raises(ValueError):
        await resumed.firmware.recover(Mock(), "mic")
    assert fw.path.exists()
    sdk.verify_recovery.return_value = _snapshot(unit_id=_UNIT, physical_mute=False)
    if error == "pcm":
        with pytest.raises(RuntimeError):
            await resumed.firmware.recover(Mock(), "mic")
        assert fw.path.exists()
    else:
        await resumed.firmware.recover(Mock(), "mic")
        assert not fw.path.exists()
    sdk.install.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_flash_continues_without_control(
    maintenance: tuple[Session, Mock], owner: Mock, disconnect: bool
) -> None:
    session, sdk = maintenance
    session.firmware.allowed = (_UNIT, _NEW)
    ws: Any = session.ws
    incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    reports: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    ws.receive_json.side_effect = incoming.get
    ws.send_json.side_effect = reports.put_nowait
    release = threading.Event()
    command = _maintenance()

    def install(**kwargs: Any) -> Any:
        assert owner.close.called and owner.capture.return_value.stop.called
        assert session.firmware.path.exists()
        kwargs["progress"]("writing")
        assert release.wait(3)
        owner.read.return_value = sdk.install.return_value
        owner.firmware_preflight.return_value = Xvf3800FirmwarePlan(
            _UNIT, _NEW, _OLD, "updated", "port", "digest2", False, "stereo"
        )
        return sdk.install.return_value

    async def status(phase: str) -> dict[str, Any]:
        async with asyncio.timeout(3):
            while True:
                report = await reports.get()
                state: dict[str, Any] = report["firmware"]
                if state["phase"] == phase:
                    return state

    sdk.install.side_effect = install
    task = asyncio.create_task(session.run(asyncio.Queue(), False))
    try:
        assert (await status("idle"))["id"] == ""
        incoming.put_nowait(command)
        assert (await status("ready"))["flash_allowed"]
        incoming.put_nowait(command | {"action": "flash"})
        assert not (await status("preparing"))["flash_allowed"]
        await status("writing")
        incoming.put_nowait(command | {"action": "flash"})
        incoming.put_nowait({"type": "start"})
        if disconnect:
            incoming.put_nowait({})
            async with asyncio.timeout(2):
                while not incoming.empty():
                    await asyncio.sleep(0)
        release.set()
        if disconnect:
            with pytest.raises(KeyError):
                await task
            resumed = Session(session.config, Mock(), ws, None, firmware=session.firmware)
            await resumed.refresh()
            await resumed.report("hello")
            await resumed.audio.close()
            await resumed.array.close()
        done = await status("done")
        assert done["current"] == _NEW and done["profile"] == "updated" and not done["flash_allowed"]
        assert not session.firmware.path.exists() and not session.request
        if not disconnect:
            incoming.put_nowait(_maintenance(target=_OLD, profile="updated"))
            assert (await status("ready"))["target"] == _OLD
        sdk.install.assert_called_once()
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("aec", [False, True])
async def test_exact_input_and_reset(tmp_path: Path, owner: Mock, aec: bool) -> None:
    session = _session(tmp_path, aec)
    await session.refresh()
    await session.report("hello")
    physical = owner.aec if aec else owner.capture
    assert physical.call_args.kwargs["channel_selection"].mapping == (0,)
    assert physical.call_args.kwargs["xvf_session"] is owner
    owner.apply.assert_not_called()
    await session.receive(_command())
    assert physical.call_args.kwargs["channel_selection"].mapping == (1,)
    if aec:
        assert owner.capture.call_args.kwargs["channel_selection"] is None
    assert session.actual == {"microphone": "mic", "speaker": "pc"}
    ws: Any = session.ws
    state = ws.send_json.call_args.args[0]
    assert state["revision"] == 10 and state["xvf"]["revision"] == 1
    assert state["xvf"]["actual"] == {"route_0": "7:3"} and state["xvf"]["actual_channel"] == 1
    await session.receive(_command(revision=2, values={}, channel=None))
    assert physical.call_args.kwargs["channel_selection"].mapping == (0,)
    owner.apply.assert_called_with({})
    saved = Config.load(session.config.path).xvf["unit", "stereo"]
    assert saved.revision == 2 and saved.channel is None and not saved.values
    await session.audio.close()
    await session.array.close()
    owner.reset.assert_not_called()


@pytest.mark.asyncio
async def test_stale_invalid_and_reconnect(tmp_path: Path, owner: Mock) -> None:
    session = _session(tmp_path)
    await session.refresh()
    await session.receive(_command())
    cases: list[dict[str, Any]] = [
        dict(revision=0),
        dict(revision=1),
        dict(channel=True),
        dict(channel=2),
        dict(unit="other"),
        dict(profile="six"),
        dict(microphone="other"),
        dict(values={"route_0": "wrong"}),
        dict(values={"unknown": True}),
        dict(values={"route_0": float("nan")}),
    ]
    for invalid in cases:
        await session.receive(_command(**({"revision": 2} | invalid)))
    owner.apply.assert_called_once()
    await session.audio.close()
    await session.array.close()
    owner.reset.assert_called_once()
    resumed = _session(tmp_path)
    await resumed.refresh()
    assert owner.apply.call_count == 2
    assert resumed.array.channel == 1
    await resumed.audio.close()
    await resumed.array.close()
    owner.read.return_value = _snapshot(profile_id="six", channels=6)
    changed = _session(tmp_path)
    await changed.refresh()
    assert changed.array.channel == 0 and changed.array.preference.revision == 0
    assert owner.apply.call_count == 2
    await changed.audio.close()
    await changed.array.close()
    owner.read.return_value = _snapshot(unit_id="other")
    wrong = _session(tmp_path)
    await wrong.refresh()
    assert wrong.array.error == "ambiguous" and not wrong.actual["microphone"]
    await wrong.array.close()
    assert owner.apply.call_count == 2


@pytest.mark.asyncio
async def test_failure_retains_request_not_false_success(tmp_path: Path, owner: Mock) -> None:
    session = _session(tmp_path)
    await session.refresh()
    owner.apply.side_effect = Xvf3800Error("readback", "private path")
    await session.receive(_command())
    ws: Any = session.ws
    state = ws.send_json.call_args.args[0]
    xvf = state["xvf"]
    assert xvf["revision"] == 1 and xvf["error"] == "readback" and xvf["actual_channel"] is None
    assert xvf["actual"] != xvf["values"] and not state["actual"]["microphone"]
    assert "private path" not in str(state)
    await session.array.close()


@pytest.mark.asyncio
async def test_denial_disconnect_and_implicit_routes(
    tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(tmp_path)
    probe = Mock(side_effect=Xvf3800Error("permission", "private path"))
    monkeypatch.setattr(Xvf3800Session, "probe", probe)
    await session.refresh()
    assert session.array.fields(False) == {"xvf": {"microphone": "mic", "error": "permission"}}
    monkeypatch.setattr(client, "snapshots", lambda logger: (_devices("other"), _devices("usb")))
    await session.refresh()
    assert session.array.error == "disconnected" and not session.actual["microphone"]
    session.config.save(Settings(), 11)
    await session.refresh(force=True)
    assert not any(session.actual.values()) and not session.array.fields(False)
    probe.assert_called_once()
    owner.apply.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("aec", [False, True])
async def test_check_preserves_small_quantum_onset(tmp_path: Path, owner: Mock, aec: bool) -> None:
    session = _session(tmp_path, aec)
    loop_thread = threading.get_ident()

    def check() -> None:
        assert threading.get_ident() != loop_thread
        assert not session.actual["microphone"]
        for value in range(1001, 1180):
            _emit(owner, value)

    owner.check_capture.side_effect = check
    await session.refresh()
    await session.activate("manual")
    assert session.request
    async with asyncio.timeout(2):
        for value in range(1000, 1180):
            pcm = await session.audio.read()
            assert np.all(pcm == value)
    await session.audio.close()
    await session.array.close()


@pytest.mark.asyncio
async def test_repeated_bad_start_never_admits_or_replays(tmp_path: Path, owner: Mock) -> None:
    session = _session(tmp_path)
    owner.check_capture.side_effect = Xvf3800Error("unhealthy", "private path")
    for attempt in range(2):
        await session.refresh()
        await session.activate("manual")
        assert session.array.error == "unhealthy" and not session.request and not any(session.actual.values())
        assert (session._retry_at is not None) == (attempt == 0)
        assert "private path" not in session.error
        owner.capture.return_value.stop.assert_called_with(immediate=True)
    await session.array.close()


@pytest.mark.asyncio
async def test_monitor_ends_active_turn_and_reopens_without_replay(tmp_path: Path, owner: Mock) -> None:
    session = _session(tmp_path)
    owner.check_capture.side_effect = [None, Xvf3800Error("unhealthy", "private path"), None]
    ws: Any = session.ws
    messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    ws.send_json.side_effect = messages.put
    ws.receive_json.side_effect = asyncio.Queue[dict[str, Any]]().get
    task = asyncio.create_task(session.run(asyncio.Queue(), True))
    try:
        async with asyncio.timeout(5):
            assert (await messages.get())["actual"]["microphone"] == "mic"
            activation = await messages.get()
            assert activation["type"] == "activate"
            assert await messages.get() == {"type": "end", "id": activation["id"]}
            failed = await messages.get()
            assert failed["xvf"]["error"] == "unhealthy" and failed["xvf"]["actual_channel"] is None
            assert not any(failed["actual"].values()) and "private path" not in str(failed)
            restored = await messages.get()
            assert restored["actual"]["microphone"] == "mic" and restored["xvf"]["error"] == ""
            assert not session.request and not session.source.samples
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_direction_updates_without_blocking_capture(
    tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner.read.return_value = _snapshot(doa=True, physical_mute=False)
    owner.observe.return_value = Xvf3800Observation(physical_mute=False, buttons=(False,))
    sample = dict(angle_deg=359, speech=True, azimuth_deg=(0.0, None, 359.5, 90.0), energy=(0.0, 1.0, None, 4.0))
    reads: list[float] = []
    loop_thread = threading.get_ident()

    def read() -> SimpleNamespace:
        assert threading.get_ident() != loop_thread
        reads.append(time.monotonic())
        if len(reads) == 2:
            raise Xvf3800Error("readback", "private path")
        return SimpleNamespace(**sample)

    owner.direction.side_effect = read
    session = _session(tmp_path)
    ws: Any = session.ws
    outgoing: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    drained = asyncio.Event()
    resume = asyncio.Event()

    async def send(message: dict[str, Any]) -> None:
        await outgoing.put(message)
        if "direction" in message["xvf"]:
            await resume.wait()

    async def capture(pcm: np.ndarray[Any, Any]) -> None:
        if pcm[0] == 3000:
            drained.set()

    monkeypatch.setattr(session, "capture", capture)
    ws.send_json.side_effect = send
    ws.receive_json.side_effect = asyncio.Queue[dict[str, Any]]().get
    task = asyncio.create_task(session.run(asyncio.Queue(), False))
    try:
        async with asyncio.timeout(5):
            assert "direction" not in (await outgoing.get())["xvf"]
            first = (await outgoing.get())["xvf"]["direction"]
            age = first.pop("age_ms")
            assert type(age) is int and age >= 0 and first == sample
            _emit(owner, 3000)
            await drained.wait()
            resume.set()
            await asyncio.sleep(0.02)
            await session.report()
            assert (await outgoing.get())["xvf"]["direction"]["age_ms"] > age
            failed = await outgoing.get()
            assert "direction" not in failed["xvf"] and not failed["xvf"]["error"]
            assert "private path" not in str(failed) and failed["actual"]["microphone"] == "mic"
            assert reads[1] - reads[0] >= 0.5
            assert (await outgoing.get())["xvf"]["direction"]["angle_deg"] == 359
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_direction_privacy_and_route_loss(tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    owner.read.return_value = _snapshot(doa=True, physical_mute=False)
    owner.direction.return_value = SimpleNamespace(
        angle_deg=None, speech=False, azimuth_deg=(None,) * 4, energy=(0.0,) * 4
    )
    session = _session(tmp_path)
    ws: Any = session.ws
    await session.refresh()
    monkeypatch.setattr(xvf, "asyncio", SimpleNamespace(**(vars(asyncio) | {"sleep": AsyncMock()})))

    async def poll(mute: bool | None) -> dict[str, Any]:
        owner.observe.return_value = Xvf3800Observation(physical_mute=mute, buttons=(False,))
        session._poll = asyncio.create_task(session.array.observe(direction=True))
        await asyncio.wait({session._poll})
        if await session._observation():
            await session.report()
        state: dict[str, Any] = ws.send_json.call_args.args[0]["xvf"]
        return state

    try:
        silent = (await poll(False))["direction"]
        assert silent["angle_deg"] is None and not silent["speech"]
        for mute in (True, None):
            owner.direction.reset_mock()
            assert "direction" not in await poll(mute)
            owner.direction.assert_not_called()
            assert "direction" in await poll(False)
        owner.direction.side_effect = [None]
        assert "direction" not in await poll(False)
        owner.direction.side_effect = None
        assert "direction" in await poll(False)
        for muted in (True, False):
            settings = asdict(session.config.settings) | {"muted": muted}
            await session.configure(dict(settings=settings, revision=session.config.revision + 1))
            assert "direction" not in ws.send_json.call_args.args[0]["xvf"]
            owner.direction.reset_mock()
            assert ("direction" in await poll(False)) is not muted
            assert owner.direction.call_count == int(not muted)
        owner.observe.side_effect = Xvf3800Error("disconnected", "private path")
        assert "direction" not in await poll(False)
        assert not session.actual["microphone"]
        owner.observe.side_effect = None
        owner.read.return_value = _snapshot(doa=False, physical_mute=False)
        await session.refresh()
        owner.direction.reset_mock()
        await poll(False)
        owner.direction.assert_not_called()
    finally:
        await session.audio.close()
        await session.array.close()


@pytest.mark.asyncio
async def test_button_is_not_mute(tmp_path: Path, owner: Mock) -> None:
    session = _session(tmp_path)
    await session.refresh()
    for mute in (None, True):
        status = Xvf3800Observation(physical_mute=mute, buttons=(True,))
        session._poll = asyncio.create_task(asyncio.sleep(0, result=(status, None)))
        await session._poll
        await session._observation()
        await session.activate("manual")
        assert bool(session.request) == (mute is None)
    assert not session.config.settings.muted
    owner.apply.assert_not_called()
    await session.audio.close()
    await session.array.close()


def _lights(**changes: Any) -> dict[str, Any]:
    return (
        dict(
            type="xvf_lighting",
            microphone="mic",
            unit="unit",
            profile="stereo",
            revision=1,
            enabled=True,
            brightness=30,
        )
        | changes
    )


async def _settle(light: Lighting, expected: str) -> None:
    if light.task is not None:
        await light.task
    assert light.actual == expected


@pytest.mark.asyncio
async def test_lighting_lifecycle(tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await _settle(light, "off")
    owner.set_led.assert_called_once_with("off")
    assert not light.preference.enabled and light.preference.brightness == 60
    await session.receive(_lights())
    await session.activate("wake")
    await _settle(light, "wake")
    assert 0 < owner.set_led.call_args.kwargs["colors"][0] & 255 < 50
    await session.end("expired")
    await _settle(light, "unknown")
    await session.activate("wake")
    voice = np.full(320, 4000, dtype=np.int16)
    quiet = np.zeros_like(voice)
    await session.capture(voice)
    await _settle(light, "input")
    assert len(set(owner.set_led.call_args.kwargs["colors"])) > 2
    assert await session.source.get() is voice
    await session.capture(quiet)
    await _settle(light, "waiting")
    assert 0 in owner.set_led.call_args.kwargs["colors"]
    await session.end("expired")
    await _settle(light, "unknown")
    await session.activate("manual")
    await _settle(light, "off")
    admitted = asyncio.Event()

    async def conversation(*args: Any, **kwargs: Any) -> None:
        kwargs["admitted"]()
        admitted.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(client, "converse", conversation)
    await session.receive(dict(type="grant", id=session.request, url="ws://127.0.0.1:1234", token="test"))
    await asyncio.wait_for(admitted.wait(), 1)
    await _settle(light, "ready")
    assert owner.set_led.call_args.args == ("solid",)
    session.state("speaking")
    await _settle(light, "waiting")
    session.state("listening")
    await _settle(light, "ready")
    session.state("speaking")
    await session.play(np.full(16000, 3000, dtype=np.int16))
    await _settle(light, "speaking")
    colors = owner.set_led.call_args.kwargs["colors"]
    assert colors[:6] == colors[6:] and len(set(colors)) > 2
    session.state("listening")
    await _settle(light, "speaking")
    await session.capture(voice)
    await _settle(light, "input")
    assert not session.audio.playing()
    await session.capture(quiet)
    await session.play(voice)
    await _settle(light, "speaking")
    await asyncio.sleep(0.25)
    await _settle(light, "ready")
    await session.end("expired")
    await _settle(light, "unknown")
    await session.end("session_closed", notify=False)
    await _settle(light, "off")
    await session.audio.close()
    await session.array.close()


@pytest.mark.asyncio
async def test_lighting_revision_mute_and_reconnect(tmp_path: Path, owner: Mock) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await _settle(light, "off")
    for invalid in (
        dict(microphone="other"),
        dict(unit="other"),
        dict(profile="other"),
        dict(revision=True),
        dict(brightness=True),
        dict(brightness=0),
        dict(brightness=101),
        dict(enabled=1),
    ):
        await session.receive(_lights(**invalid))
    assert not session.config.lighting
    await session.receive(_lights(brightness=1))
    await session.activate("manual")
    request, audio_route = session.request, session.audio
    await session.capture(np.full(320, 3000, dtype=np.int16))
    await _settle(light, "input")
    await session.receive(_lights(revision=2, brightness=100))
    await _settle(light, "input")
    assert owner.set_led.call_args.kwargs["brightness"] == 100
    await session.receive(_lights(revision=3, enabled=False))
    await session.receive(_lights(revision=2))
    await _settle(light, "off")
    assert session.request == request and session.audio is audio_route and not light.preference.enabled
    await session.receive(_lights(revision=4))
    await _settle(light, "input")
    owner.set_led.reset_mock()
    for mute in (True, False):
        status = Xvf3800Observation(physical_mute=mute, buttons=(False,))
        session._poll = asyncio.create_task(asyncio.sleep(0, result=(status, None)))
        await session._poll
        await session._observation()
        if mute:
            assert not session.request and light.error == "muted"
            owner.set_led.assert_not_called()
    await _settle(light, "off")
    owner.set_led.assert_called_once_with("off")
    await session.audio.close()
    await session.array.close()
    resumed = _session(tmp_path)
    await resumed.refresh()
    restored = resumed.array.lighting
    assert restored is not None and restored.preference.revision == 4
    assert restored.preference.brightness == 30
    await _settle(restored, "off")
    assert resumed.array.preference.revision == 0
    await resumed.receive(_lights(revision=5, enabled=False))
    await resumed.audio.close()
    await resumed.array.close()
    restarted = _session(tmp_path)
    await restarted.refresh()
    await restarted.activate("wake")
    assert restarted.array.lighting is not None
    await _settle(restarted.array.lighting, "off")
    assert all(c == call("off") for c in owner.set_led.call_args_list)
    await restarted.end("expired")
    await restarted.audio.close()
    await restarted.array.close()


@pytest.mark.asyncio
async def test_lighting_coalesces_and_releases_after_usb_failure(tmp_path: Path, owner: Mock) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await _settle(light, "off")
    await session.receive(_lights())
    owner.set_led.side_effect = Xvf3800Error("io", "private path")
    await session.activate("manual")
    voice = np.full(320, 3000, dtype=np.int16)
    await session.capture(voice)
    await _settle(light, "unknown")
    state = session.array.fields(True)["xvf"]
    assert state["lighting"]["error"] == "io" and not state["error"] and "private path" not in str(state)
    assert session.request and await session.source.get() is voice
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def block(effect: str, **kwargs: Any) -> None:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)

    owner.set_led.reset_mock()
    owner.set_led.side_effect = block
    await session.capture(np.zeros_like(voice))
    await asyncio.wait_for(entered.wait(), 1)
    for _ in range(10):
        await session.capture(voice)
        await session.capture(np.zeros_like(voice))
    await session.end("session_closed", notify=False)
    await session.audio.close()
    owner.close.assert_not_called()
    release.set()
    await session.array.close()
    assert owner.set_led.call_count == 2 and owner.set_led.call_args == call("off")
    owner.close.assert_called_once()


@pytest.mark.asyncio
async def test_lighting_reports_without_button_changes(
    tmp_path: Path, owner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    owner.observe.return_value = Xvf3800Observation(physical_mute=False, buttons=(False,))
    owner.set_led.side_effect = Xvf3800Error("readback", "private path")
    session = _session(tmp_path)
    ws: Any = session.ws
    incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    outgoing: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    ws.receive_json.side_effect = incoming.get
    ws.send_json.side_effect = outgoing.put
    running = asyncio.create_task(session.run(asyncio.Queue(), False))
    try:
        async with asyncio.timeout(3):
            initial = await outgoing.get()
            assert initial["type"] == "hello"
            if not initial["xvf"]["lighting"]["error"]:
                initial = await outgoing.get()
            assert initial["xvf"]["lighting"]["error"] == "readback"
            with monkeypatch.context() as patch:
                patch.setattr(session.config, "save_lighting", Mock(side_effect=OSError("private path")))
                await incoming.put(_lights())
                failed = (await outgoing.get())["xvf"]["lighting"]
                assert failed["revision"] == 0 and failed["error"] == "rejected"
            owner.set_led.side_effect = None
            await incoming.put(_lights())
            assert (await outgoing.get())["xvf"]["lighting"]["revision"] == 1
            actual = (await outgoing.get())["xvf"]["lighting"]
            assert actual["actual"] == "off" and not actual["error"]
            await incoming.put(dict(type="start"))
            activation = await outgoing.get()
            assert activation["type"] == "activate"
            _emit(owner, 3000)
            assert (await outgoing.get())["xvf"]["lighting"]["actual"] == "input"
            _emit(owner, 0)
            assert (await outgoing.get())["xvf"]["lighting"]["actual"] == "waiting"
            writes = owner.set_led.call_count
            await asyncio.sleep(0.38)
            assert 2 <= owner.set_led.call_count - writes <= 4 and outgoing.empty()
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running


def test_soft_ready_wake_and_error_timing() -> None:
    ready = [render("ready", step, 0, 12) for step in range(41)]
    assert all(frame.effect == "solid" for frame in ready)
    levels = [frame.colors[0] & 255 for frame in ready]
    assert levels[0] == levels[-1] == max(levels) and 0.64 < min(levels) / max(levels) < 0.66
    assert max(abs(a - b) for a, b in zip(levels, levels[1:])) <= 8
    assert 4.3 < PERIOD * 40 < 4.5
    assert 2.9 < PERIOD * DURATION["error"] < 3.1
    wake = [render("wake", step, 0, 12).colors[0] & 255 for step in range(DURATION["wake"])]
    assert wake[0] < 30 and wake[-1] == 255 and all(0 < b - a < 70 for a, b in zip(wake, wake[1:]))


def test_reply_brightness_range_exceeds_microphone_without_clipping() -> None:
    def span(mode: str, index: int) -> int:
        quiet, loud = (render(mode, 0, level, 12).colors[index] & 255 for level in (0, 1))
        assert 0 < quiet < loud
        return loud - quiet

    # Compare the blue highlight and the violet trough of the two- and one-band patterns.
    assert 1.17 < span("speaking", 0) / span("input", 0) < 1.23
    assert 1.17 < span("speaking", 3) / span("input", 6) < 1.23


@pytest.mark.parametrize("zones", [6, 12])
def test_rotating_tail_and_voice_geometry(zones: int) -> None:
    sector = render("waiting", 0, 0, zones).colors
    assert len(sector) == zones and len(set(sector)) >= 3
    shifted = render("waiting", 1, 0, zones).colors
    assert 0 < shifted[1] & 255 < sector[0] & 255
    assert render("waiting", 15, 0, zones).colors == sector[zones // 2 :] + sector[: zones // 2]
    assert render("waiting", 30, 0, zones).colors == sector
    assert 3.2 < 30 * PERIOD < 3.4
    for mode in ("input", "speaking"):
        quiet = render(mode, 0, 0.1, zones).colors
        loud = render(mode, 0, 0.9, zones).colors
        assert sum(c & 255 for c in quiet) < sum(c & 255 for c in loud)
        assert min(c & 255 for c in quiet) > 125
        for i in range(100):
            left = render(mode, 0, i / 100, zones).colors
            right = render(mode, 0, (i + 1) / 100, zones).colors
            for a, b in zip(left, right, strict=True):
                assert all(abs(((a >> bit) & 255) - ((b >> bit) & 255)) < 6 for bit in (0, 8, 16))
    assert render("input", 0, 0.4, zones) != render("speaking", 0, 0.4, zones)


@pytest.mark.asyncio
async def test_reactive_levels_cut_and_fade(tmp_path: Path, owner: Mock) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await session.receive(_lights())
    await session.activate("manual")
    session.media = asyncio.create_task(asyncio.sleep(60))
    await session.capture(np.full(1600, 800, dtype=np.int16))
    await _settle(light, "input")
    quiet = owner.set_led.call_args.kwargs["colors"]
    await session.capture(np.full(1600, 6000, dtype=np.int16))
    await asyncio.sleep(0.16)
    await _settle(light, "input")
    assert sum(c & 255 for c in quiet) < sum(c & 255 for c in owner.set_led.call_args.kwargs["colors"])
    await session.capture(np.zeros(320, dtype=np.int16))
    await session.play(np.full(4800, 120, dtype=np.int16))
    await _settle(light, "speaking")
    quiet = owner.set_led.call_args.kwargs["colors"]
    await session.play(np.full(4800, 6000, dtype=np.int16))
    await asyncio.sleep(0.16)
    await _settle(light, "speaking")
    assert sum(c & 255 for c in quiet) < sum(c & 255 for c in owner.set_led.call_args.kwargs["colors"])
    await session.capture(np.full(1600, 2000, dtype=np.int16))
    await _settle(light, "input")
    owner.set_led.reset_mock()
    await session.end("local_stop")
    assert not session.request and not session.audio.playing()
    await asyncio.sleep(0.85)
    await _settle(light, "off")
    levels = [c.kwargs["colors"][0] & 255 for c in owner.set_led.call_args_list[:-1]]
    assert len(levels) >= 5 and all(a > b > 0 for a, b in zip(levels, levels[1:]))
    owner.set_led.assert_called_with("off")
    await session.audio.close()
    await session.array.close()


@pytest.mark.asyncio
async def test_three_error_pulses_and_override(tmp_path: Path, owner: Mock) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await _settle(light, "off")
    await session.receive(_lights())
    await session.activate("manual")
    owner.set_led.reset_mock()
    await session.receive(dict(type="deny", id=session.request, reason="busy"))
    assert not session.request
    await asyncio.sleep(3.35)
    await _settle(light, "off")
    red = [c.kwargs["colors"][0] >> 16 for c in owner.set_led.call_args_list[:-1]]
    assert sum(a < 150 <= b for a, b in zip(red, red[1:])) == 3
    assert min(red) > 0 and max(abs(a - b) for a, b in zip(red, red[1:])) < 100
    await session.activate("manual")
    await session.end("media_failed")
    await _settle(light, "unknown")
    await session.receive(_lights(revision=2, enabled=False))
    await _settle(light, "off")
    owner.set_led.assert_called_with("off")
    owner.set_led.reset_mock()
    await session.receive(_lights(revision=3))
    for reason in ("lost", "muted"):
        await session.activate("manual")
        await session.receive(dict(type="deny", id=session.request, reason=reason))
    await asyncio.sleep(0.2)
    owner.set_led.assert_not_called()
    await session.audio.close()
    await session.array.close()


@pytest.mark.asyncio
async def test_short_hardware_mute_and_persistent_failure(tmp_path: Path, owner: Mock) -> None:
    owner.read.return_value = _snapshot(led=True, physical_mute=False)
    session = _session(tmp_path)
    await session.refresh()
    light = session.array.lighting
    assert light is not None
    await _settle(light, "off")
    await session.receive(_lights())
    await session.activate("manual")
    owner.set_led.side_effect = Xvf3800Error("muted", "private path")
    session.state("thinking")
    await _settle(light, "unknown")
    assert light.error == "muted"
    owner.set_led.side_effect = None
    light.physical_mute(False)
    await _settle(light, "waiting")
    owner.set_led.reset_mock()
    owner.set_led.side_effect = Xvf3800Error("io", "private path")
    await asyncio.sleep(0.36)
    await _settle(light, "unknown")
    assert light.error == "io" and owner.set_led.call_count == 1
    owner.set_led.side_effect = None
    await session.end("media_failed")
    await _settle(light, "off")
    assert owner.set_led.call_count == 2 and owner.set_led.call_args == call("off")
    await session.audio.close()
    await session.array.close()
