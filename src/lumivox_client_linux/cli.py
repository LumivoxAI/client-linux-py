"""Explicit device opt-in; identity and help never touch audio."""

import os
import sys
import json
import fcntl
import signal
import asyncio
import argparse
from pathlib import Path

from lumivox_core.logger import LogMode, LoggingConfig, get_logger, shutdown_logging, configure_logging

from .config import Config
from .transport import PairingError, reset


async def run(config: Config, token: str, manual: bool, allowed: tuple[str, str] | None = None) -> None:
    from .connection import connect

    commands: asyncio.Queue[str] = asyncio.Queue(1)
    loop = asyncio.get_running_loop()

    def enqueue(command: str) -> None:
        if commands.full():
            if command != "stop":
                return
            commands.get_nowait()
        commands.put_nowait(command)

    task = asyncio.current_task()
    assert task is not None
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    loop.add_signal_handler(signal.SIGUSR1, enqueue, "manual")
    loop.add_signal_handler(signal.SIGUSR2, enqueue, "stop")
    try:
        await connect(config, get_logger(), token, commands, manual, allowed)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        loop.remove_signal_handler(signal.SIGUSR1)
        loop.remove_signal_handler(signal.SIGUSR2)


def main() -> None:
    parser = argparse.ArgumentParser(prog="lumivox-client")
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    parser.add_argument("--config", type=Path, default=root / "lumivox/client.toml")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("id", help="initialize or show installation UUID without opening devices")
    sub.add_parser("devices", help="enumerate PipeWire nodes")
    sub.add_parser("reset", help="forget pairing and cached address; keep ID and preferences")
    start = sub.add_parser("run", help="open configured devices; USR1 activates, USR2 stops")
    start.add_argument("--activate", action="store_true", help="one manual activation on initial connection")
    start.add_argument("--allow-xvf-flash", metavar="UNIT:TARGET", help="authorize one confirmed XVF Upgrade attempt")
    recovery = sub.add_parser("recover-xvf", help="verify manual recovery locally; may reset USB, never flash")
    recovery.add_argument("--microphone", required=True, help="exact PipeWire microphone ID")
    recovery.add_argument("--confirm-reset", required=True, action="store_true", help="allow reset and local PCM check")
    args = parser.parse_args()
    mode = LogMode.DEV if args.action == "run" and sys.stdout.isatty() else LogMode.PROD
    configure_logging(LoggingConfig(application="lumivox-client", mode=mode))
    try:
        if args.action == "devices":
            from .audio import devices

            microphones, speakers = devices(get_logger())
            print(json.dumps(dict(microphones=microphones, speakers=speakers), ensure_ascii=False))
            return
        path: Path = args.config.resolve()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error("a client is already running for this configuration")
            config = Config.load(path)
            if args.action == "id":
                print(config.device_id)
                return
            if args.action == "reset":
                reset(path)
                config.cache_url("")
                print("Pairing removed. Compare codes again on the next run.")
                return
            from .firmware import Firmware, permission

            if args.action == "recover-xvf":
                from lumivox_devicelab import DevicelabError

                try:
                    asyncio.run(Firmware(config).recover(get_logger(), args.microphone))
                except (DevicelabError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    parser.error(
                        f"Recovery not verified ({type(exc).__name__}); check original board, port and idle ALSA"
                    )
                print("XVF recovery verified. Restart the client normally.")
                return
            try:
                allowed = permission(args.allow_xvf_flash) if args.allow_xvf_flash is not None else None
            except ValueError:
                parser.error("--allow-xvf-flash requires UNIT:TARGET (64 lowercase hex digits and a stereo image ID)")
            token = ""
            if config.url.startswith("ws://"):
                token = os.environ.get("LUMIVOX_DEVICE_TOKEN", "")
                if len(token) < 32 or not token.isascii() or not token.isprintable():
                    parser.error("loopback ws diagnostics require LUMIVOX_DEVICE_TOKEN (32+ ASCII characters)")
            print(f"lumivox-client PID {os.getpid()}", flush=True)
            asyncio.run(run(config, token, args.activate, allowed))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except PairingError as exc:
        parser.error(str(exc))
    except ImportError as exc:
        parser.error(f"check native Devicelab 0.2.0+, runtime libraries and client dependencies ({type(exc).__name__})")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(f"check client TOML, [wake] classifier path/SHA-256 and model cache ({type(exc).__name__})")
    finally:
        shutdown_logging()
