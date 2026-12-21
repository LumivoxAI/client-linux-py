"""Pair once with two human approvals. Never present credentials before checking the TLS leaf."""

import os
import ssl
import sys
import json
import socket
import asyncio
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

import aiohttp

from .config import Config, endpoint


class PairingError(Exception):
    """The operator must resolve a trust decision before starting again."""


def reset(path: Path) -> None:
    path.with_suffix(".credentials.json").unlink(missing_ok=True)


def _save(path: Path, token: str, pin: bytes) -> None:
    temporary = NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    try:
        with temporary:
            json.dump({"token": token, "pin": pin.hex()}, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


async def _confirm(code: str) -> None:
    if not sys.stdin.isatty():
        raise PairingError("First pairing requires an interactive terminal")
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    fd = sys.stdin.fileno()
    try:
        while True:
            print(f"Compare {code} with the server GUI. Codes match? [y/N] ", end="", flush=True)
            # Disarm queued readiness callbacks before reusing the event for another line.
            loop.add_reader(fd, ready.set)
            try:
                await ready.wait()
            finally:
                loop.remove_reader(fd)
            ready.clear()
            # Linux canonical TTY: one line, at most 4096 bytes. Avoid TextIOWrapper read-ahead.
            line = os.read(fd, 4096)
            if not line.endswith(b"\n"):
                raise PairingError("Pairing input ended before confirmation")
            try:
                answer = line.decode("utf-8").strip().lower()
            except UnicodeDecodeError:
                print("Invalid UTF-8 input ignored. Please enter y or yes to confirm, or n to decline.")
                continue
            if answer not in {"y", "yes"}:
                raise PairingError("Local pairing declined")
            return
    except OSError as exc:
        raise PairingError("Pairing terminal I/O failed") from exc


async def _approval(ws: aiohttp.ClientWebSocketResponse) -> str:
    response = await ws.receive()
    if response.type != aiohttp.WSMsgType.TEXT:
        raise PairingError("Server declined or closed pairing")
    message = response.json()
    if not isinstance(message, dict) or message.get("type") != "paired":
        raise PairingError("Server did not approve pairing")
    token = message.get("token")
    if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable():
        raise PairingError("Invalid pairing response")
    return token


async def _pair(session: aiohttp.ClientSession, url: str, path: Path) -> tuple[str, bytes]:
    # No bearer or cookies on this untrusted socket. Authenticate its binding out of band.
    async with session.ws_connect(url, ssl=False, max_msg_size=4096) as ws:
        tls: ssl.SSLObject | None = ws.get_extra_info("ssl_object")
        if tls is None or not (binding := tls.get_channel_binding("tls-unique")):
            raise PairingError("TLS channel binding unavailable")
        certificate = tls.getpeercert(binary_form=True)
        if not certificate:
            raise PairingError("Missing TLS certificate")
        pin = hashlib.sha256(certificate).digest()
        code = int.from_bytes(hashlib.sha256(binding).digest(), "big") % 1_000_000
        await ws.send_json({"name": socket.gethostname()})
        local = asyncio.create_task(_confirm(f"{code:06d}"))
        server = asyncio.create_task(_approval(ws))
        try:
            async with asyncio.timeout(180):
                _, token = await asyncio.gather(local, server)
        except TimeoutError as exc:
            raise PairingError("Pairing timed out; restart to compare a new code") from exc
        finally:
            local.cancel()
            server.cancel()
            await asyncio.gather(local, server, return_exceptions=True)
        _save(path, token, pin)
        return token, pin


async def _reject_redirect(
    session: aiohttp.ClientSession, context: object, params: aiohttp.TraceRequestRedirectParams
) -> None:
    params.response.close()
    raise aiohttp.ClientError("Control redirects are not permitted")


@asynccontextmanager
async def control(
    config: Config, url: str, token: str
) -> AsyncIterator[tuple[aiohttp.ClientWebSocketResponse, bytes | None]]:
    url = endpoint(url)
    # ws_connect does not expose allow_redirects. Abort before aiohttp follows Location.
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(_reject_redirect)
    timeout = aiohttp.ClientTimeout(total=10, sock_connect=5)
    async with aiohttp.ClientSession(
        timeout=timeout, trace_configs=[trace], cookie_jar=aiohttp.DummyCookieJar()
    ) as session:
        pin = None
        if url.startswith("wss://"):
            path = config.path.with_suffix(".credentials.json")
            if path.exists():
                try:
                    stored = json.loads(path.read_text())
                    token, pin = stored["token"], bytes.fromhex(stored["pin"])
                    if len(pin) != 32 or not isinstance(token, str) or not token:
                        raise ValueError
                except (ValueError, KeyError, TypeError) as exc:
                    raise PairingError("Invalid credentials; check pairing or use reset") from exc
            else:
                token, pin = await _pair(session, f"{url}/v1/pair/{config.device_id}", path)
        async with session.ws_connect(
            f"{url}/v1/devices/{config.device_id}",
            ssl=aiohttp.Fingerprint(pin) if pin is not None else True,
            headers={"Authorization": f"Bearer {token}"},
            heartbeat=10,
            max_msg_size=65536,
        ) as ws:
            yield ws, pin
