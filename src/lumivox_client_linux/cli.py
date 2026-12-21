"""Explicit device opt-in; identity and help never touch audio."""

import os
import json
import signal
import asyncio
import argparse
from pathlib import Path

from lumivox_core.logger import LoggingConfig, get_logger, shutdown_logging, configure_logging

from .config import Config


async def run(config: Config, token: str, manual: bool) -> None:
    # Load the native RTC SDK before capture starts, not on the first grant.
    from importlib import import_module

    import_module("livekit.rtc")
    from .client import connect

    commands: asyncio.Queue[str] = asyncio.Queue(1)
    loop = asyncio.get_running_loop()

    def enqueue(command: str) -> None:
        if commands.full():
            if command != "stop":
                return
            commands.get_nowait()
        commands.put_nowait(command)

    loop.add_signal_handler(signal.SIGUSR1, enqueue, "manual")
    loop.add_signal_handler(signal.SIGUSR2, enqueue, "stop")
    try:
        await connect(config, get_logger(), token, commands, manual)
    finally:
        loop.remove_signal_handler(signal.SIGUSR1)
        loop.remove_signal_handler(signal.SIGUSR2)


def main() -> None:
    parser = argparse.ArgumentParser(prog="lumivox-client")
    parser.add_argument("--config", type=Path, default=Path.home() / ".config/lumivox/client.toml")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("id", help="initialize or show installation UUID without opening devices")
    sub.add_parser("devices", help="enumerate PipeWire nodes")
    start = sub.add_parser("run", help="open configured devices; USR1 activates, USR2 stops")
    start.add_argument("--activate", action="store_true", help="one manual activation on initial connection")
    args = parser.parse_args()
    configure_logging(LoggingConfig(application="lumivox-client"))
    try:
        if args.action == "devices":
            from .audio import devices

            microphones, speakers = devices(get_logger())
            print(json.dumps(dict(microphones=microphones, speakers=speakers), ensure_ascii=False))
            return
        config = Config.load(args.config)
        if args.action == "id":
            print(config.device_id)
            return
        token = os.environ.get("LUMIVOX_DEVICE_TOKEN", "")
        if len(token) < 32 or not token.isascii() or not token.isprintable():
            parser.error("set LUMIVOX_DEVICE_TOKEN to the provisioned device secret (32+ ASCII characters)")
        print(f"lumivox-client PID {os.getpid()}", flush=True)
        asyncio.run(run(config, token, args.activate))
    except KeyboardInterrupt:
        pass
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(f"check client configuration and model files ({type(exc).__name__})")
    finally:
        shutdown_logging()
