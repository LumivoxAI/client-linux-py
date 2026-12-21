# Pair and run

Only with permission to open PipeWire devices. `just start` from the client checkout bootstraps or syncs its own `.venv` and runs the client. For device-free initialization use `just postclone` then `just client id`. `just client` invokes `.venv/bin/lumivox-client`; put `--config FILE` before a subcommand for a separate installation. One process per config. Stop with Ctrl+C before editing.

## First start

- Fresh `$XDG_CONFIG_HOME/lumivox/client.toml` (default `~/.config/lumivox/client.toml`) gets UUIDv4, hostname, preferences and `[wake]`. Old `.state.json` identity, applied settings and revision migrate once into TOML. Do not copy identity or credentials between installations.
- Marina is local, **not bundled**: `/home/rean/projects/lumivox_ai/data/model/oww/marina/v2/marina_dnn_ex1000_64.onnx`, SHA-256 `277fe873654cdf40f8c8bc8a033fa941cc6fecad6d7edb805f416f0027287384`. If elsewhere, edit `wake.classifier_path` after `id`. For another trusted openWakeWord classifier (float32 `[1,N,96]` to `[1,1]`), supply its independently verified `classifier_sha256` and calibrate the generated policy (16 kHz samples). WakeLab verifies Silero v6.2.1 and openWakeWord features v0.5.1 under `wake.model_root` (default `$XDG_CACHE_HOME/lumivox/models` or `~/.cache/lumivox/models`); existing shared files are copied, missing dependencies downloaded before audio. For manual-only remove `[wake]` and both subtables. Existing files without wake stay manual.
- Start either side first. Allow IPv4 mDNS `_lumivox._tcp.local.` (UDP 5353), hub WSS (normally TCP 17433), RTC WSS (TCP 17434) and the server's media ports. With multicast blocked set top-level `url = "wss://192.0.2.1:17433"` using the real server address. Empty `url` tries authenticated `last_url` then discovery; explicit URL disables discovery.
- In a terminal compare all six digits with the pending client in the trusted server GUI. Only on a match type `y` and Enter and approve in the GUI. Never automate approval. The client stores a private adjacent `.credentials.json` with the certificate pin and token, checks the pin before authentication and for RTC, and reconnects automatically. On mismatch refuse. For a known certificate replacement, lost credentials or interrupted pairing after GUI approval, revoke the record in the GUI, run `just client reset`, then pair again. Reset keeps UUID and settings.

If `Invalid UTF-8` appears, the client discarded the whole answer. Ask the operator to compare the code again and enter `y` or `yes` only on a match. Empty input declines. The original three-minute deadline still applies.

## Operation

The microphone can stay live beyond `follow_up` when the selected ready agent signals user speech in the current conversation. Markers contain no text. A lost end holds for at most 30 seconds from start; a timely end allows up to 15 seconds for the reply. Audible playback restores normal follow-up timing. Stop, mute or disconnect takes priority. For a cut-off turn check `conversation_ended` → `reason`: `expired` is a timeout, `media_failed` an RTC failure, `local_stop` or `remote_stop` an explicit stop.

Keep proxy settings for model downloads. The client bypasses HTTP(S) and ALL proxies for local LiveKit signaling, including the pinned TLS bridge. Do not unset proxies in the parent shell or rely on `NO_PROXY` for the SDK.

For `capture_failed`, check `reason` in the terminal or the GUI error. Queue overflow, microphone restart or loss of the AEC route ends the conversation. Wait for the routes to recover before asking the operator to repeat the command. Never replay partial audio.

New clients and configs missing `[settings].aec` default to PipeWire WebRTC echo cancellation. A saved `aec = false` survives restarts. Use **Эхоподавление** in the GUI to change it. Select the actual playback output as the reference. If audio startup fails with AEC enabled, check the PipeWire echo-cancel module and WebRTC plugin.

Allow up to 95 seconds from grant for cold agent subscription and readiness, including an initial RTC connection limited to 20 seconds. The 25-second PCM limit is independent. Excess trailing silence is dropped, not replayed; speech overflow including internal pauses aborts the conversation.

Verify the client is online in the GUI. Check available and actual routes. Empty IDs in `[settings]` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known `microphone` and `speaker` IDs (`just client devices`), set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Change preferences via GUI; the client persists them. Idle rescans every minute, not mid-dialogue. With missing audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start from GUI or say “Марина”. Idle PCM stays local. `muted` suppresses input; `volume` (0–1) scales assistant audio only. Neither changes system controls. `aec` needs PipeWire WebRTC and creates a temporary visible source. `follow_up` is top-level seconds (0 < value ≤ 300). Control loss discards the conversation. For diagnostics `just client run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment; never put it in TOML or logs.
