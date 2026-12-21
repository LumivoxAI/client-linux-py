# Development

[Usage](usage.md) · [Русский](../ru/development.md)

Run recipes from `client-linux-py`. Run `just postclone` once for a new environment, then `just sync` after dependency changes. `uv workspace dir` identifies the active root.

The parent workspace owns `uv.lock` and resolves the local Lumivox members. Client recipes target a dedicated `.venv` in this checkout, never the server environment. The workspace disables CPU `onnxruntime`; `just sync` selects STTlab’s GPU extra for the CPU provider. Run `just lock` before syncing changed dependencies. Do not run bare `uv sync` in the workspace.
- **Standalone:** the root is this checkout. Git dependencies track `master` on GitHub, with exact commits recorded in the local `uv.lock`. WakeLab brings the CPU wheel. Never install both ONNX Runtime wheels. Refresh the standalone lock in an independent checkout outside the workspace; use `uv lock --upgrade-package lumivox-wakelab` for an intentional WakeLab update.

## Commands

| Recipe | Purpose |
| --- | --- |
| `just start` | Bootstrap/sync the client environment and run the [interactive client](usage.md); opens audio after authentication |
| `just lock` / `just lock_check` | Update / verify the active lock |
| `just fmt` / `just fmt_check` | Format / check formatting with Ruff |
| `just lint` / `just lint_fix` | Inspect / fix lint findings |
| `just typecheck` | Strict mypy |
| `just test tests/test_runtime.py` | Check the native runtime without hardware or weights |
| `just precommit` | Check lock, format, lint, types, tests and imports |
| `just build` | Build this package's sdist and wheel in `dist/` without workspace source overrides |

Keep typed client code in `src/lumivox_client_linux/` and focused regression tests in `tests/`. See the [agent guide](../../AGENTS.md) for task handoff and documentation rules. Update both languages and the [consumer skill](../llm/client-linux-py/SKILL.md) with changes to documented behavior.

The transport and bridge tests need the `openssl` CLI. They generate temporary self-signed certificates and use loopback sockets, not a deployed hub or the LAN.

`just audio-smoke` launches private PipeWire and WirePlumber policy with virtual devices and WebRTC AEC. `just rtc-smoke` additionally needs the sibling research environment and SFU from `just -f ../research/justfile rtc-install`, with loopback ports 17880–17882 free. It starts a temporary hub and agent, checks admission, 500/900 Hz audio, mute, stop and reconnect. Both clear inherited environment variables for their child processes and need dbus-run-session and PipeWire CLI tools. No hardware or cloud services.
