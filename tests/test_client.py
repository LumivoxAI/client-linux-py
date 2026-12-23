import json
import socket
import tomllib
from uuid import UUID, uuid4
from pathlib import Path

import numpy as np
import pytest

from lumivox_client_linux import connection
from lumivox_client_linux.config import Config, Settings, endpoint
from lumivox_client_linux.uplink import Uplink


def test_new_installation_and_editable_preferences(tmp_path: Path) -> None:
    path = tmp_path / "private/client.toml"
    cfg = Config.load(path)
    data = tomllib.loads(path.read_text())
    assert UUID(data["device_id"]).version == 4
    assert data["name"] == socket.gethostname()
    assert cfg.follow_up == data["follow_up"] == 30
    assert data["settings"]["aec"] is True
    assert data["settings"]["microphone_fallback"] and data["settings"]["speaker_fallback"]
    assert data["wake"]["classifier_path"].endswith("/marina/v2/marina_dnn_ex1000_64.onnx")
    cfg.cache_url("wss://192.0.2.1:17433")
    path.write_text(path.read_text().replace('microphone = ""', 'microphone = "desk"'))
    resumed = Config.load(path)
    assert resumed.device_id == cfg.device_id and resumed.settings.microphone == "desk"
    assert resumed.last_url == "wss://192.0.2.1:17433" and not resumed.url


@pytest.mark.parametrize(("content", "expected"), [("", 30), ("follow_up = 5", 5), ("follow_up = 2.5", 2.5)])
def test_existing_follow_up_survives_reload(tmp_path: Path, content: str, expected: float) -> None:
    path = tmp_path / "client.toml"
    path.write_text(f'{content}\n[settings]\nmicrophone = "mic"\n')
    assert Config.load(path).follow_up == expected
    assert tomllib.loads(path.read_text())["follow_up"] == expected
    assert Config.load(path).follow_up == expected


def test_migration_preserves_applied_preferences_and_manual_mode(tmp_path: Path) -> None:
    path = tmp_path / "client.toml"
    path.write_text('name="room"\n[settings]\nmicrophone="old"\nspeaker="sink"\n')
    state = path.with_suffix(".state.json")
    device = str(uuid4())
    state.write_text(json.dumps({"device_id": device, "revision": 9, "settings": {"microphone": "current"}}))
    cfg = Config.load(path)
    assert not state.exists() and cfg.wake is None
    assert cfg.device_id == device and cfg.revision == 9 and cfg.settings == Settings("current")
    assert Config.load(path).settings == cfg.settings


@pytest.mark.asyncio
async def test_cached_then_moved_hub_and_explicit_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config.load(tmp_path / "client.toml")
    old, new = "wss://192.0.2.1:17433", "wss://192.0.2.2:17999"
    scans = 0

    async def scan() -> list[str]:
        nonlocal scans
        scans += 1
        return [old, new]

    monkeypatch.setattr(connection, "discover", scan)
    cfg.cache_url(old)
    assert [url async for url in connection.candidates(cfg)] == [old, new]
    cfg.url = new
    assert [url async for url in connection.candidates(cfg)] == [new]
    assert scans == 1


def test_restart_keeps_identity_and_last_applied_settings(tmp_path: Path) -> None:
    path = tmp_path / "client.toml"
    path.write_text('name="room"\n[settings]\nmicrophone="mic"\nspeaker="sink"\n')
    first = Config.load(path)
    assert UUID(first.device_id).version == 4
    assert first.settings.aec and tomllib.loads(path.read_text())["settings"]["aec"] is True
    last = Settings("other", "sink", muted=True, volume=0.25, aec=False)
    first.save(last, 7)
    resumed = Config.load(path)
    assert (resumed.device_id, resumed.settings, resumed.revision) == (first.device_id, last, 7)
    assert resumed.path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("url", ["ws://example.org", "ws://localhost.example", "ws://x@localhost", "http://127.0.0.1"])
def test_reject_insecure_endpoints(url: str) -> None:
    with pytest.raises(ValueError):
        endpoint(url)


async def _check_separator(source: Uplink) -> None:
    size = 0
    while not source.empty():
        chunk = await source.get()
        assert not chunk.any()
        size += chunk.size
    assert size == 19200


@pytest.mark.asyncio
async def test_full_command_cannot_be_spliced_to_next_turn_after_admission() -> None:
    source = Uplink()
    command = np.ones(source.LIMIT, dtype=np.int16)
    assert source.offer(command, True)
    assert source.offer(np.zeros(32000, dtype=np.int16), False)
    assert await source.get() is command
    assert not source.offer(command[:320], True)


@pytest.mark.asyncio
async def test_full_cold_command_survives_larger_live_capture_and_recovers_after_silence() -> None:
    source = Uplink()
    first = np.ones(160, dtype=np.int16)
    rest = np.full(source.LIMIT - first.size, 2, dtype=np.int16)
    assert source.offer(first, True)
    assert source.offer(rest, True)
    assert await source.get() is first
    assert source.offer(np.zeros(512, dtype=np.int16), False)
    assert source.samples + source.silence <= source.LIMIT
    assert await source.get() is rest
    assert (await source.get()).size == first.size
    quiet = np.zeros(19200 - first.size, dtype=np.int16)
    assert source.offer(quiet, False)
    assert source.offer(first, True)
    assert await source.get() is quiet
    assert await source.get() is first


@pytest.mark.asyncio
async def test_long_cold_wait_keeps_command_but_never_joins_discontinuous_speech() -> None:
    word = np.ones(6400, dtype=np.int16)
    quiet = np.zeros(16000, dtype=np.int16)
    source = Uplink()
    assert source.offer(word, True)
    for _ in range(90):
        assert source.offer(quiet, False)
        assert source.samples + source.silence <= 25 * 16000
    assert not source.offer(word, True)
    assert await source.get() is word
    await _check_separator(source)
    assert source.offer(word, True)
    assert await source.get() is word


@pytest.mark.asyncio
async def test_cold_start_preserves_words_and_internal_pause_not_idle_tail() -> None:
    source = Uplink()
    word = np.ones(6400, dtype=np.int16)
    pause = np.zeros(11000, dtype=np.int16)
    assert source.offer(word, True)
    assert source.offer(pause, False)
    assert source.offer(-word, True)
    assert source.offer(np.zeros(12 * 16000, dtype=np.int16), False)
    np.testing.assert_array_equal(await source.get(), word)
    np.testing.assert_array_equal(await source.get(), pause)
    np.testing.assert_array_equal(await source.get(), -word)
    await _check_separator(source)
    assert not source.offer(np.zeros(25 * 16000 + 1, dtype=np.int16), True)


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [11000, 19200, 48000])
async def test_live_backlog_preserves_pause_edges_and_every_speech_sample(length: int) -> None:
    source = Uplink()
    first = np.arange(24000, dtype=np.int16)
    gap = np.arange(length, dtype=np.int16)
    second = -first
    assert source.offer(first, True)
    assert source.offer(second, True)
    np.testing.assert_array_equal(await source.get(), first)
    for offset in range(0, length, 513):
        assert source.offer(gap[offset : offset + 513], False)
    assert source.offer(first, True)
    expected = gap if length <= 19200 else np.concatenate((gap[:17920], gap[-1280:]))
    actual = np.concatenate([await source.get() for _ in range(source.qsize())])
    np.testing.assert_array_equal(actual, np.concatenate((second, expected, first)))


@pytest.mark.asyncio
@pytest.mark.parametrize("gap_size", [18000, 19200, 36000])
async def test_wake_drain_preserves_full_separator_without_an_extra_idle_tail(gap_size: int) -> None:
    source = Uplink(wake=True)
    word = np.full(320, 4000, dtype=np.int16)
    gap = np.arange(gap_size, dtype=np.int16)
    assert source.offer(word, True)
    assert source.offer(gap, False)
    assert await source.get() is word
    parts = [await source.get() for _ in range(source.qsize())]
    np.testing.assert_array_equal(np.concatenate(parts), gap[:19200])
    assert source.empty() and not source.silence


@pytest.mark.asyncio
async def test_closed_cold_pause_and_live_silence_without_backlog_are_not_compressed() -> None:
    source = Uplink()
    word = np.ones(512, dtype=np.int16)
    pause = np.arange(40000, dtype=np.int16)
    for chunk in (word, pause, word):
        assert source.offer(chunk, chunk is word)
    for chunk in (word, pause, word):
        assert await source.get() is chunk
    for chunk in np.array_split(pause, 100):
        assert source.offer(chunk, False)
        assert await source.get() is chunk
