# Development checks

Transport and bridge tests need the `openssl` command and temporary loopback sockets. No system trust changes or deployed hub required.

Run in the configured client checkout. `just test tests/test_runtime.py` isolates native runtime selection. `just precommit` checks the active lock, Ruff formatting and lint, strict mypy, pytest and package imports. Use `just fmt` and `just lint_fix` for mechanical fixes. A pass establishes environment readiness, not a working assistant.

After dependency edits run `just lock` and `just sync`. Check `uv workspace dir`: a parent root updates only the shared lock. Refresh the repository's own `uv.lock` in an independent copy outside the workspace. A branch reference is mutable; use `uv lock --upgrade-package lumivox-wakelab` only for an intentional WakeLab refresh. Run `just lock_check` in each context.

`just build` writes the client wheel and source archive under `dist/` without local uv source overrides. A standalone install needs access to the declared Git dependencies or a populated cache. Do not publish as part of a build.

`just audio-smoke` launches private PipeWire and WirePlumber policy with virtual devices and WebRTC AEC. `just rtc-smoke` additionally needs the sibling research environment and SFU from `just -f ../research/justfile rtc-install`, with loopback ports 17880–17882 free. It starts a temporary hub and agent, checks admission, 500/900 Hz audio, mute, stop and reconnect. Both clear inherited environment variables for their child processes and need dbus-run-session and PipeWire CLI tools. No hardware or cloud services.

Run `just rtc-latency-smoke` separately with the same prerequisites. It holds agent readiness for 1150 ms and measures three tones from the virtual microphone to the RTC receiver. Expect the first to wait and the next two to arrive within 350 ms each. Require `turn_latency` with `reply/turn/speech_end = 1/1/3` and `estimated_response_ms` within 100 ms (strictly) of the independent virtual microphone end to sink monitor onset. This tolerance is a regression check, not a precision guarantee. This uses manual activation, not wake detection or recognition. The uplink limit is not an end-to-end response bound.

Run serially. Each of these three recipes accepts a client virtual environment directory as its first argument (default `.venv`). Audio smoke interrupts a backpressured submission and resumes playback.

To test a trusted staged Linux x86_64 Devicelab wheel, set `wheel` to its path and `sha256` to the producer's SHA-256. Run `just wheel-smoke "$wheel" "$sha256"`. Requires system Python 3.13 or 3.14, the wheel's native libraries, sibling `core` and `wakelab` checkouts, RTC prerequisites and readable child `/proc/PID/maps`. It installs the client in a temporary environment in the system temporary directory without Rust or system Python packages, checks import paths and extension bytes against the archive, then runs the three private tests. Both RTC runs must show that extension loaded without GStreamer or GI in the client. Do not sync the workspace or replace the default environment.
