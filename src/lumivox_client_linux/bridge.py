"""Pin every RTC signaling connection before forwarding any SDK bytes."""

import ssl
import asyncio
import hashlib
from contextlib import suppress, asynccontextmanager
from urllib.parse import urlsplit
from collections.abc import AsyncIterator

from .config import endpoint


async def _pipe(source: asyncio.StreamReader, destination: asyncio.StreamWriter) -> None:
    while data := await source.read(65536):
        destination.write(data)
        await destination.drain()


@asynccontextmanager
async def rtc_endpoint(url: str, pin: bytes | None) -> AsyncIterator[str]:
    url = endpoint(url)
    if pin is None:
        if not url.startswith("ws://"):
            raise ValueError("Unpaired RTC requires loopback ws")
        yield url
        return
    parsed = urlsplit(url)
    if parsed.scheme != "wss" or not parsed.hostname or len(pin) != 32:
        raise ValueError("Paired RTC requires pinned wss")
    host = parsed.hostname
    port = parsed.port or 443
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # DER pin below replaces CA/hostname authentication.
    active: set[asyncio.Task[None]] = set()

    async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(5):
                upstream, remote = await asyncio.open_connection(host, port, ssl=context, ssl_shutdown_timeout=1)
            tls: ssl.SSLObject = remote.get_extra_info("ssl_object")
            certificate = tls.getpeercert(binary_form=True)
            if not certificate or hashlib.sha256(certificate).digest() != pin:
                return
            pipes = (asyncio.create_task(_pipe(reader, remote)), asyncio.create_task(_pipe(upstream, writer)))
            try:
                await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in pipes:
                    task.cancel()
                await asyncio.gather(*pipes, return_exceptions=True)
        except OSError:
            # Refuse the local connection. The SDK reports signaling failure to the session.
            return
        finally:
            writer.close()
            if remote is not None:
                remote.close()
                with suppress(OSError):
                    await remote.wait_closed()
            with suppress(OSError):
                await writer.wait_closed()

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(relay(reader, writer))
        active.add(task)
        task.add_done_callback(active.discard)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        local_port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{local_port}{parsed.path}"
    finally:
        server.close()
        for task in active:
            task.cancel()
        server.close_clients()
        await asyncio.gather(*active, return_exceptions=True)
        await server.wait_closed()
