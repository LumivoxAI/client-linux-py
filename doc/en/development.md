# Development

[Usage](usage.md) · [Русский](../ru/development.md)

Run recipes from `client-linux-py`. Source development needs Rust (`cargo`, `rustc`), pkg-config, a C/C++ toolchain, development files for PipeWire, WebRTC Audio Processing, SpeexDSP and libsndfile, and an active lock with native Devicelab 0.2.0+. Check `uv workspace dir`. If the lock still selects 0.1.0 or Rust is unavailable, use the [wheel installation](usage.md) instead. Do not sync a wheel environment.

Use a clean checkout if `.venv` exposes system packages. `just postclone` creates an isolated client `.venv` and checks native imports. `just sync` repeats the locked installation. Rebuild the native extension after editing Rust; editable Python imports alone do not recompile it. `just client` runs the development CLI without syncing.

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

Run `just rtc-latency-smoke` separately with the same prerequisites. It holds agent readiness for 1150 ms and measures three tones from the virtual microphone to the RTC receiver. Expect the first to wait and the next two to arrive within 350 ms each. The synthetic reply must match `reply/turn/speech_end = 1/1/3` and its `estimated_response_ms` must differ by less than 100 ms from the independent virtual microphone end to sink monitor onset. This tolerance is a regression check, not a precision guarantee. This uses manual activation, not wake detection or recognition. The uplink limit is not an end-to-end response bound.

Each smoke recipe accepts a client virtual environment directory as its first argument (default `.venv`). Run serially. Audio smoke also interrupts a backpressured submission and resumes playback.

For a trusted staged Linux x86_64 Devicelab wheel, run `just wheel-smoke "$wheel" "$sha256"` with the producer's SHA-256. Requires system Python 3.13 or 3.14, the wheel's native libraries, sibling `core` and `wakelab` checkouts, RTC prerequisites and access to the child process's `/proc/PID/maps`. This creates a temporary environment in the system temporary directory, installs the client and wheel without Rust or system Python packages, verifies the imported extension against the archive and runs all three checks. Both RTC runs require that extension in the real client without GStreamer or GI. No workspace sync or lock change.
