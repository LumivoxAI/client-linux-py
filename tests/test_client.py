from uuid import UUID
from pathlib import Path

import numpy as np
import pytest

from lumivox_client_linux.config import Config, Settings, endpoint
from lumivox_client_linux.uplink import Uplink


def test_restart_keeps_identity_and_last_applied_settings(tmp_path: Path) -> None:
    path = tmp_path / "client.toml"
    path.write_text('name="room"\n[settings]\nmicrophone="mic"\nspeaker="sink"\n')
    first = Config.load(path)
    assert UUID(first.device_id).version == 4
    last = Settings("other", "sink", muted=True, volume=0.25)
    first.save(last, 7)
    resumed = Config.load(path)
    assert (resumed.device_id, resumed.settings, resumed.revision) == (first.device_id, last, 7)
    assert resumed.path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("url", ["ws://example.org", "ws://localhost.example", "ws://x@localhost", "http://127.0.0.1"])
def test_reject_insecure_endpoints(url: str) -> None:
    with pytest.raises(ValueError):
        endpoint(url)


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
