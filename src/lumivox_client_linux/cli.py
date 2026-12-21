"""Explicit device opt-in; identity and help never touch audio."""

import os
import json
import fcntl
import signal
import asyncio
import argparse
from pathlib import Path

from lumivox_core.logger import LoggingConfig, get_logger, shutdown_logging, configure_logging

from .config import Config
from .transport import PairingError, reset


async def run(config: Config, token: str, manual: bool) -> None:
    from importlib import import_module

    try:
        gi = import_module("gi")
        gi.require_version("Gst", "1.0")
        gst = import_module("gi.repository.Gst")
        gst.init(None)
    except (ImportError, ValueError) as exc:
        raise ImportError("GStreamer bindings unavailable") from exc
    if gst.version() < (1, 24) or any(
        gst.ElementFactory.find(name) is None for name in ("pipewiresrc", "pipewiresink", "appsrc", "appsink")
    ):
        raise ImportError("GStreamer 1.24+ and PipeWire plugins required")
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
        await connect(config, get_logger(), token, commands, manual)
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
    args = parser.parse_args()
    configure_logging(LoggingConfig(application="lumivox-client"))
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
            token = ""
            if config.url.startswith("ws://"):
                token = os.environ.get("LUMIVOX_DEVICE_TOKEN", "")
                if len(token) < 32 or not token.isascii() or not token.isprintable():
                    parser.error("loopback ws diagnostics require LUMIVOX_DEVICE_TOKEN (32+ ASCII characters)")
            print(f"lumivox-client PID {os.getpid()}", flush=True)
            asyncio.run(run(config, token, args.activate))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except PairingError as exc:
        parser.error(str(exc))
    except ImportError:
        parser.error("check just postclone, system PyGObject, gst-python and GStreamer 1.24+ with PipeWire plugins")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(f"check client TOML, [wake] classifier path/SHA-256 and model cache ({type(exc).__name__})")
    finally:
        shutdown_logging()
