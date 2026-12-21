import ssl
import asyncio
from urllib.parse import urlsplit

import pytest

from lumivox_client_linux.bridge import rtc_endpoint


@pytest.mark.asyncio
async def test_loopback_diagnostic_endpoint() -> None:
    async with rtc_endpoint("ws://127.0.0.1:7880/rtc", None) as endpoint:
        assert endpoint == "ws://127.0.0.1:7880/rtc"
    for url, pin in [("ws://example.org", None), ("wss://example.org", None), ("ws://127.0.0.1", bytes(32))]:
        with pytest.raises(ValueError):
            async with rtc_endpoint(url, pin):
                pytest.fail("insecure endpoint")


@pytest.mark.asyncio
@pytest.mark.parametrize("trusted", [True, False])
async def test_tls_relay_checks_leaf_before_sending(tls: tuple[ssl.SSLContext, bytes], trusted: bool) -> None:
    context, pin = tls
    received: list[bytes] = []
    closed = asyncio.Event()

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(1024):
                received.append(data)
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            closed.set()

    async with asyncio.timeout(5), await asyncio.start_server(echo, "127.0.0.1", 0, ssl=context) as server:
        port = server.sockets[0].getsockname()[1]
        async with rtc_endpoint(f"wss://127.0.0.1:{port}", pin if trusted else bytes(32)) as url:
            reader, writer = await asyncio.open_connection("127.0.0.1", urlsplit(url).port)
            writer.write(b"signaling")
            await writer.drain()
            assert await reader.read(9) == (b"signaling" if trusted else b"")
        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()
        await closed.wait()
        assert received == ([b"signaling"] if trusted else [])
