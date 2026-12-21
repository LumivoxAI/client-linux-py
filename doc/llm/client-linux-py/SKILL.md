---
name: client-linux-py
description: Set up, verify or build the Lumivox Linux Python client checkout, including local workspace versus Git dependencies and ONNX Runtime conflicts. Not for server integration, direct device control or wake model tuning.
---

# Lumivox Linux Python client

The distribution is `client-linux-py`; import `client_linux_py`. It has no runnable command, public session API, server configuration or audio loop. Do not invent connection parameters or start recording. Core, Devicelab and WakeLab are dependencies, not active services.

- [Setup and troubleshooting](references/setup.md): new checkout, local vs remote dependencies, missing native bindings or CPU provider.
- [Development checks](references/checks.md): after setup, verify changes, refresh locks or build distributions.
