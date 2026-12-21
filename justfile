workspace := `uv workspace dir`
# The Lumivox root suppresses the CPU wheel. STTlab's GPU wheel also provides CPU execution.
ort := if workspace == justfile_directory() { "" } else { "--package lumivox-sttlab --extra gpu --inexact" }
paths := "src/client_linux_py tests"

default:
    @just --list

# Expose the distribution's PyGObject and GStreamer bindings.
postclone:
    cd {{quote(workspace)}} && uv venv --allow-existing --python /usr/bin/python3 --system-site-packages
    just sync

sync:
    uv sync --package client-linux-py {{ort}}

lock:
    uv lock

lock_check:
    uv lock --check

fmt:
    uv run ruff format {{paths}}

fmt_check:
    uv run --locked ruff format --check {{paths}}

lint:
    uv run --locked ruff check {{paths}}

lint_fix:
    uv run ruff check --fix {{paths}}

typecheck:
    uv run --locked mypy

test *args:
    uv run --locked pytest {{args}}

# Check package imports without opening audio devices or contacting a server.
smoke:
    uv run --locked python -c 'import client_linux_py, lumivox_core.logger, lumivox_devicelab, lumivox_wakelab; print(client_linux_py.__file__)'

build:
    uv build --package client-linux-py --out-dir dist --no-sources

precommit: lock_check fmt_check lint typecheck test smoke
