---
name: client-linux-py
description: Install, configure, run or verify the Lumivox Linux Python client with PipeWire, local WakeLab activation and a v1 LiveKit device hub. Not for running the server, training wake models or direct DSP work.
---

# Lumivox Linux Python client

Distribution `lumivox-client-linux`, import `lumivox_client_linux`, command `lumivox-client`. Never start devices without permission. Never put credentials in configuration or logs.

- [Setup and troubleshooting](references/setup.md): checkout, system bindings, workspace isolation or ONNX Runtime conflicts.
- [Run](references/run.md): after checking prerequisites, use `just start`, compare pairing codes, retry invalid terminal input, manage trust, configure echo cancellation and fallback, start conversations, check microphone timing and diagnose capture, proxy or connection issues. For private testing without device access use Checks instead.
- [Checks](references/checks.md): offline verification, private audio tests, locks and builds.
