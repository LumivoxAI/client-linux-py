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
    assert data["settings"]["aec"] is True
    assert data["settings"]["microphone_fallback"] and data["settings"]["speaker_fallback"]
    assert data["wake"]["classifier_path"].endswith("/marina/v2/marina_dnn_ex1000_64.onnx")
    cfg.cache_url("wss://192.0.2.1:17433")
    path.write_text(path.read_text().replace('microphone = ""', 'microphone = "desk"'))
    resumed = Config.load(path)
    assert resumed.device_id == cfg.device_id and resumed.settings.microphone == "desk"
    assert resumed.last_url == "wss://192.0.2.1:17433" and not resumed.url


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
    assert (await source.get()).size <= 6400
    assert source.empty()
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
    assert (await source.get()).size <= 6400
    assert source.empty()
    assert not source.offer(np.zeros(25 * 16000 + 1, dtype=np.int16), True)
