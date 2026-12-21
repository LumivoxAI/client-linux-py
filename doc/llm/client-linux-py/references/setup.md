# Setup and troubleshooting

For normal use `just start` bootstraps the checkout. Check OS packages below and the local Marina classifier in Run before launching. The following explicit installation steps also work without that model or audio access.

Use Linux with Git, uv, just and `/usr/bin/python3` at 3.13 or 3.14. For standalone use `git clone https://github.com/LumivoxAI/client-linux-py.git` outside the Lumivox workspace. Otherwise use its existing `client-linux-py` member. From the client directory:

```sh
uv workspace dir
just postclone
just smoke
just test tests/test_runtime.py
```

`postclone` creates a system-site-packages environment in the checkout’s own `.venv` and syncs dependencies. For an existing configured environment use `just sync`. Smoke prints the imported client path; the test requires a single ONNX Runtime wheel and a CPU provider. No weights, GPU device, server or credentials are needed for these checks.

- Root equals checkout: `uv.lock` pins GitHub `master` commits of LumivoxAI/core, devicelab and wakelab. WakeLab installs `onnxruntime`.
- Lumivox parent root: check that its workspace registers the client and overrides all three Git dependencies with workspace sources. `just sync` targets only the client environment and includes STTlab's `gpu` extra because this root disables `onnxruntime`. `onnxruntime-gpu` supplies CPU execution too. Do not add a second wheel or prune the shared environment. If both are present, coordinate a clean environment rebuild with the workspace owner.

Inspect actual import origins with `.venv/bin/python -c 'import lumivox_core, lumivox_devicelab, lumivox_wakelab; print(*(m.__file__ for m in (lumivox_core, lumivox_devicelab, lumivox_wakelab)))'`. Expect sibling source trees in the workspace, installed packages otherwise.

For native audio use matching system PyGObject and gst-python, GStreamer 1.24+ with base, good and PipeWire plugins, PipeWire 1.0+ and WirePlumber 0.4.17+. Run `.venv/bin/python -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())'`. If `gi` is missing, check the interpreter ABI and system-site access before changing Python dependencies. This probe does not exercise hardware.
