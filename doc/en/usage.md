# client-linux-py

[Русский](../ru/usage.md) · [Development](development.md)

This is the Linux side of the Lumivox voice assistant. You can install the Python package and check its dependencies. There is no CLI, server protocol, audio session or wake-word configuration yet. No credentials or model downloads are required.

## Install from a checkout

Use Linux with system `/usr/bin/python3` (CPython 3.13 or 3.14), Git, [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/). For a standalone install, choose a directory outside the Lumivox workspace:

```sh
git clone https://github.com/LumivoxAI/client-linux-py.git
cd client-linux-py
just postclone
just smoke
just test
```

In an existing Lumivox checkout start at `just postclone` from the client directory. The environment is shared there. `just smoke` imports the client and all three libraries and prints the package path. `just test` checks that a single ONNX Runtime distribution supplies CPU execution for WakeLab. Neither opens devices nor contacts an assistant server.

## Linux audio prerequisites

For Devicelab audio operations, install PyGObject and gst-python for the same system Python, GStreamer 1.24+ with base, good and PipeWire plugins, PipeWire 1.0+ and WirePlumber 0.4.17+. `postclone` exposes system packages; it does not install OS dependencies. Check the bindings separately:

```sh
uv run --locked python -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())'
```

A version string confirms binding initialization, not microphone or playback access.
