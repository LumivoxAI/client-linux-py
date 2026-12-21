import os
import ssl
import sys
import json
import socket
import asyncio
import hashlib
from pathlib import Path
from collections.abc import Iterator

import pytest
import aiohttp
from aiohttp import web

from lumivox_client_linux import transport
from lumivox_client_linux.config import Config
from lumivox_client_linux.transport import PairingError, reset, control


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    master, slave = os.openpty()
    try:
        with os.fdopen(slave, encoding="utf-8") as stdin:
            monkeypatch.setattr(sys, "stdin", stdin)
            yield master
    finally:
        os.close(master)


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [b"y\n", b" YES \n", b"n\n", b"\n", b"\x04", b"y\x04"])
async def test_terminal_confirmation(terminal: int, response: bytes) -> None:
    os.write(terminal, response)
    async with asyncio.timeout(1):
        if response in {b"y\n", b" YES \n"}:
            await transport._confirm("012345")
        else:
            with pytest.raises(PairingError):
                await transport._confirm("012345")


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [b"y\n", b"n\n"])
async def test_damaged_confirmation(terminal: int, response: bytes, capsys: pytest.CaptureFixture[str]) -> None:
    os.write(terminal, b"\xd0y\n" + response)
    async with asyncio.timeout(1):
        if response == b"y\n":
            await transport._confirm("012345")
        else:
            with pytest.raises(PairingError, match="declined"):
                await transport._confirm("012345")
    output = capsys.readouterr().out
    assert "Invalid UTF-8" in output and output.count("012345") == 2


@pytest.mark.asyncio
async def test_retry_respects_deadline(terminal: int) -> None:
    os.write(terminal, b"\xd0y\n")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await transport._confirm("012345")
    assert not asyncio.get_running_loop().remove_reader(sys.stdin)


@pytest.mark.asyncio
async def test_cancel_confirmation(terminal: int) -> None:
    task = asyncio.create_task(transport._confirm("012345"))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not asyncio.get_running_loop().remove_reader(sys.stdin)


@pytest.mark.asyncio
async def test_terminal_read_error(terminal: int, monkeypatch: pytest.MonkeyPatch) -> None:
    with open(os.ttyname(sys.stdin.fileno()), "w") as write_only:
        monkeypatch.setattr(sys, "stdin", write_only)
        os.write(terminal, b"y\n")
        async with asyncio.timeout(1):
            with pytest.raises(PairingError, match="I/O"):
                await transport._confirm("012345")


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", ["local", "server", "redirect", ""])
async def test_pairing(
    tmp_path: Path, tls: tuple[ssl.SSLContext, bytes], monkeypatch: pytest.MonkeyPatch, reject: str
) -> None:
    server_tls, expected_pin = tls
    auths: list[str] = []
    codes: list[str] = []
    cfg = Config.load(tmp_path / "client.toml")
    secret = cfg.path.with_suffix(".credentials.json")

    async def confirm(code: str) -> None:
        codes.append(code)
        if reject == "local":
            raise PairingError("Local refusal")

    async def pair(request: web.Request) -> web.StreamResponse:
        assert "Authorization" not in request.headers
        assert request.transport is not None
        binding = request.transport.get_extra_info("ssl_object").get_channel_binding("tls-unique")
        codes.append(f"{int.from_bytes(hashlib.sha256(binding).digest(), 'big') % 1_000_000:06d}")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        assert await ws.receive_json() == {"name": socket.gethostname()}
        if reject != "server":
            await ws.send_json({"type": "paired", "token": "secret"})
        await ws.close()
        return ws

    async def device(request: web.Request) -> web.StreamResponse:
        auths.append(request.headers.get("Authorization", ""))
        if reject == "redirect":
            raise web.HTTPFound("/redirected")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.close()
        return ws

    async def redirected(request: web.Request) -> web.Response:
        auths.append("redirected")
        return web.Response()

    app = web.Application()
    app.router.add_get(f"/v1/pair/{cfg.device_id}", pair)
    app.router.add_get(f"/v1/devices/{cfg.device_id}", device)
    app.router.add_get("/redirected", redirected)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls)
    await site.start()
    monkeypatch.setattr(transport, "_confirm", confirm)
    url = f"wss://127.0.0.1:{runner.addresses[0][1]}"
    try:
        if reject in {"local", "server"}:
            with pytest.raises(PairingError):
                async with control(cfg, url, ""):
                    pytest.fail("rejection ignored")
            assert not secret.exists() and not auths
        elif reject == "redirect":
            with pytest.raises(aiohttp.ClientError):
                async with control(cfg, url, ""):
                    pytest.fail("redirect followed")
            assert auths == ["Bearer secret"]
        else:
            for _ in range(2):
                async with control(cfg, url, "ignored") as (ws, pin):
                    assert pin == expected_pin
            assert len(codes) == 2 and codes[0] == codes[1]
            assert secret.stat().st_mode & 0o077 == 0
            assert "secret" not in cfg.path.read_text()
            secret.write_text(json.dumps({"token": "secret", "pin": bytes(32).hex()}))
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                async with control(cfg, url, ""):
                    pytest.fail("certificate mismatch ignored")
            assert auths == ["Bearer secret", "Bearer secret"]
            reset(cfg.path)
            assert not secret.exists() and Config.load(cfg.path).device_id == cfg.device_id
    finally:
        await runner.cleanup()
