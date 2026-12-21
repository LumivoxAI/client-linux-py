workspace := `uv workspace dir`
# The Lumivox root suppresses the CPU wheel. STTlab's GPU wheel also provides CPU execution.
ort := if workspace == justfile_directory() { "" } else { "--package lumivox-sttlab --extra gpu --inexact" }
export UV_PROJECT_ENVIRONMENT := justfile_directory() / ".venv"
paths := "src/lumivox_client_linux tests tools"

default:
    @just --list

# Expose the distribution's PyGObject and GStreamer bindings.
postclone:
    uv venv --allow-existing --python /usr/bin/python3 --system-site-packages "$UV_PROJECT_ENVIRONMENT"
    just sync

sync:
    uv sync --locked --package lumivox-client-linux {{ort}}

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
    uv run --no-sync python -c 'import lumivox_client_linux, lumivox_core.logger, lumivox_devicelab, lumivox_wakelab; print(lumivox_client_linux.__file__)'

build:
    uv build --package lumivox-client-linux --out-dir dist --no-sources

client *args:
    uv run --no-sync lumivox-client {{args}}

# Bootstrap this checkout, then run one client for the selected installation.
start:
    #!/usr/bin/env bash
    set -eu
    if [[ ! -x .venv/bin/python ]]; then just postclone; else just sync; fi
    exec .venv/bin/lumivox-client run

audio-smoke:
    tools/isolated.sh .venv/bin/python tools/audio_smoke.py --microphone lumivox.isolated.mic --speaker lumivox.isolated.speaker

rtc-smoke:
    tools/isolated.sh ../.venv/bin/python tools/rtc_smoke.py

precommit: lock_check fmt_check lint typecheck test smoke
