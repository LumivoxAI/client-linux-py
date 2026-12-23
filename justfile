workspace := `uv workspace dir`
# The Lumivox root suppresses the CPU wheel. STTlab's GPU wheel also provides CPU execution.
ort := if workspace == justfile_directory() { "" } else { "--package lumivox-sttlab --extra gpu --inexact" }
export UV_PROJECT_ENVIRONMENT := justfile_directory() / ".venv"
paths := "src/lumivox_client_linux tests tools"

default:
    @just --list

# Build the native development environment. For a binary installation use wheel-install.
postclone: sync

sync:
    /usr/bin/python3 -I tools/check_dev.py {{quote(workspace)}}/uv.lock
    uv sync --locked --python /usr/bin/python3 --package lumivox-client-linux {{ort}}
    just smoke

lock:
    uv lock

lock_check:
    uv lock --check

fmt:
    uv run --no-sync ruff format {{paths}}

fmt_check:
    uv run --no-sync ruff format --check {{paths}}

lint:
    uv run --no-sync ruff check {{paths}}

lint_fix:
    uv run --no-sync ruff check --fix {{paths}}

typecheck:
    uv run --no-sync mypy

test *args:
    uv run --no-sync pytest {{args}}

# Check package imports without opening audio devices or contacting a server.
smoke:
    uv run --no-sync python -c 'import sys, lumivox_client_linux.audio, lumivox_core.logger, lumivox_wakelab; print(lumivox_client_linux.__file__, sys.modules["lumivox_devicelab._native"].__file__)'

build:
    uv build --package lumivox-client-linux --out-dir dist --no-sources

client *args:
    uv run --no-sync lumivox-client {{args}}

# Run the development client. Installed wheels launch directly, without sync.
start: sync
    .venv/bin/lumivox-client run

audio-smoke venv=".venv":
    tools/isolated.sh {{quote(venv)}}/bin/python tools/audio_smoke.py --microphone lumivox.isolated.mic --speaker lumivox.isolated.speaker

rtc-smoke venv=".venv" extension="":
    tools/isolated.sh ../.venv/bin/python tools/rtc_smoke.py --client {{quote(venv)}}/bin/lumivox-client --extension {{quote(extension)}}

rtc-latency-smoke venv=".venv" extension="":
    tools/isolated.sh ../.venv/bin/python tools/rtc_smoke.py --client {{quote(venv)}}/bin/lumivox-client --extension {{quote(extension)}} --latency

wheel-install wheel sha256 venv:
    /usr/bin/python3 -I tools/wheel_smoke.py {{quote(wheel)}} {{quote(sha256)}} --install {{quote(venv)}}

wheel-smoke wheel sha256:
    /usr/bin/python3 -I tools/wheel_smoke.py {{quote(wheel)}} {{quote(sha256)}}

precommit: lock_check fmt_check lint typecheck test smoke
