"""Discovery supplies candidates, never authority. One session owns all media."""

import os
import time
import random
import asyncio
from importlib import import_module
from collections.abc import AsyncIterator

import aiohttp
from zeroconf import Error, IPVersion, InterfaceChoice, ServiceStateChange
from zeroconf.asyncio import AsyncZeroconf, AsyncServiceBrowser
from lumivox_devicelab import DevicelabError
from lumivox_core.logger import Logger

from .wake import Wake
from .client import Session
from .config import Config
from .firmware import Firmware
from .transport import control

_SERVICE = "_lumivox._tcp.local."


async def discover() -> list[str]:
    # Reopen sockets on each scan: the network interface itself may have changed.
    names: set[str] = set()

    def changed(*, name: str, state_change: ServiceStateChange, **_: object) -> None:
        if state_change is ServiceStateChange.Removed:
            names.discard(name)
        elif len(names) < 16:
            names.add(name)

    loopback = os.environ.get("LUMIVOX_MDNS_LOOPBACK") == "1"
    async with AsyncZeroconf(
        interfaces=["127.0.0.1"] if loopback else InterfaceChoice.All, ip_version=IPVersion.V4Only
    ) as zc:
        async with AsyncServiceBrowser(zc.zeroconf, _SERVICE, handlers=[changed]):
            await asyncio.sleep(1)
            services = await asyncio.gather(*(zc.async_get_service_info(_SERVICE, n, 1500) for n in names))
    return list(
        dict.fromkeys(
            f"wss://{address}:{info.port}"
            for info in services
            if info and info.port
            for address in info.parsed_addresses(IPVersion.V4Only)
            if not loopback or address == "127.0.0.1"
        )
    )


async def candidates(config: Config) -> AsyncIterator[str]:
    if config.url:
        yield config.url
        return
    if config.last_url:
        yield config.last_url
    for url in await discover():
        if url != config.last_url:
            yield url


async def connect(
    config: Config,
    logger: Logger,
    token: str,
    commands: asyncio.Queue[str],
    manual: bool,
    allowed: tuple[str, str] | None = None,
) -> None:
    firmware = Firmware(config, allowed)
    wake = Wake.from_config(config.wake) if config.wake is not None else None
    # Downloads are complete. Native LiveKit can ignore NO_PROXY even for the local pinning bridge.
    # Keep proxies out of the dedicated client process across all grants and reconnects.
    keys = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    proxies = {key: os.environ.pop(key) for key in keys if key in os.environ}
    delay = 1.0
    try:
        import_module("livekit.rtc")
        while True:
            try:
                async for url in candidates(config):
                    started = time.monotonic()
                    try:
                        async with control(config, url, token) as (ws, pin):
                            if pin is not None:
                                config.cache_url(url)
                            while not commands.empty():
                                commands.get_nowait()
                            initial, manual = manual, False
                            await Session(config, logger, ws, wake, pin, firmware).run(commands, initial)
                    except (
                        aiohttp.ClientError,
                        OSError,
                        DevicelabError,
                        RuntimeError,
                        ValueError,
                        TypeError,
                        KeyError,
                    ) as exc:
                        logger.warning("device_disconnected", reason=type(exc).__name__)
                    if time.monotonic() - started > 30:
                        delay = 1.0
            except (OSError, Error) as exc:
                logger.warning("discovery_failed", reason=type(exc).__name__)
            logger.info("waiting_for_hub")
            await asyncio.sleep(random.uniform(delay / 2, delay))
            delay = min(delay * 2, 15)
    finally:
        os.environ.update(proxies)
        if wake:
            wake.close()
