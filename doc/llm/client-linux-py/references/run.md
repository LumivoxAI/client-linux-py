# Pair and run

Only with permission to open PipeWire devices. Put `--config FILE` before a subcommand for a separate installation. One process per config. Stop with Ctrl+C before editing.

- Wheel installation: launch `"$venv/bin/lumivox-client" run` directly without sync. For device-free initialization use `"$venv/bin/lumivox-client" id`. Substitute that executable for `just client` below.
- Source development only: `just start` syncs `.venv` and runs the client. For device-free initialization use `just postclone` then `just client id`. `just client` invokes `.venv/bin/lumivox-client`.

For `just start` or `lumivox-client run`, keep stdout on a terminal for readable logs. Pipe or redirect stdout for one JSON object per event (INFO and above in both modes). Separate plain-text PID and pairing prompts before parsing.

## First start

- Fresh `$XDG_CONFIG_HOME/lumivox/client.toml` (default `~/.config/lumivox/client.toml`) gets UUIDv4, hostname, preferences and `[wake]`. Old `.state.json` identity, applied settings and revision migrate once into TOML. Do not copy identity or credentials between installations.
- Marina is local, **not bundled**: `/home/rean/projects/lumivox_ai/data/model/oww/marina/v2/marina_dnn_ex1000_64.onnx`, SHA-256 `277fe873654cdf40f8c8bc8a033fa941cc6fecad6d7edb805f416f0027287384`. If elsewhere, edit `wake.classifier_path` after `id`. For another trusted openWakeWord classifier (float32 `[1,N,96]` to `[1,1]`), supply its independently verified `classifier_sha256` and calibrate the generated policy (16 kHz samples). WakeLab verifies Silero v6.2.1 and openWakeWord features v0.5.1 under `wake.model_root` (default `$XDG_CACHE_HOME/lumivox/models` or `~/.cache/lumivox/models`); existing shared files are copied, missing dependencies downloaded before audio. For manual-only remove `[wake]` and both subtables. Existing files without wake stay manual.
- Start either side first. Allow IPv4 mDNS `_lumivox._tcp.local.` (UDP 5353), hub WSS (normally TCP 17433), RTC WSS (TCP 17434) and the server's media ports. With multicast blocked set top-level `url = "wss://192.0.2.1:17433"` using the real server address. Empty `url` tries authenticated `last_url` then discovery; explicit URL disables discovery.
- In a terminal compare all six digits with the pending client in the trusted server GUI. Only on a match type `y` and Enter and approve in the GUI. Never automate approval. The client stores a private adjacent `.credentials.json` with the certificate pin and token, checks the pin before authentication and for RTC, and reconnects automatically. On mismatch refuse. For a known certificate replacement, lost credentials or interrupted pairing after GUI approval, revoke the record in the GUI, run `just client reset`, then pair again. Reset keeps UUID and settings.

If `Invalid UTF-8` appears, the client discarded the whole answer. Ask the operator to compare the code again and enter `y` or `yes` only on a match. Empty input declines. The original three-minute deadline still applies.

## Operation

After local reply playback the microphone stays live for 30 seconds by default on new installations or when the key is absent. Existing values, including five seconds, are preserved. To opt in on an existing installation, set `follow_up = 30` before the first TOML table.

The microphone can stay live beyond `follow_up` when the selected ready agent signals user speech in the current conversation. Markers contain no text. A lost end holds for at most 30 seconds from start; a timely end allows up to 15 seconds for the reply. Audible playback restores normal follow-up timing. Stop, mute or disconnect takes priority. For a cut-off turn check `conversation_ended` → `reason`: `expired` is a timeout, `media_failed` an RTC failure, `local_stop` or `remote_stop` an explicit stop.

Keep proxy settings for model downloads. The client bypasses HTTP(S) and ALL proxies for local LiveKit signaling, including the pinned TLS bridge. Do not unset proxies in the parent shell or rely on `NO_PROXY` for the SDK.

For `capture_failed`, check `reason` in the terminal or the GUI error. Queue overflow, microphone restart or loss of the AEC route ends the conversation. Wait for the routes to recover before asking the operator to repeat the command. Never replay partial audio.

New clients and configs missing `[settings].aec` default to PipeWire WebRTC echo cancellation. A saved `aec = false` survives restarts. Use **Эхоподавление** in the GUI to change it. Select the actual playback output as the reference. If audio startup fails with AEC enabled, check the PipeWire echo-cancel module and WebRTC plugin.

Allow up to 95 seconds from grant for cold agent subscription and readiness, including an initial RTC connection limited to 20 seconds. The 25-second PCM limit is independent. Excess trailing silence is dropped, not replayed; speech overflow including internal pauses aborts the conversation.

The first command waits for admission. Allow ongoing silence longer than 1.2 seconds for the client to catch up. Pauses already enclosed by speech before admission stay intact. WakeLab mode protects short replies above steady background noise even if VAD misses them. A reply masked by noise may still be lost. Continuous speech or fluctuating noise can delay catch-up.

Once caught up, live audio bypasses the wait for WakeLab decisions; interruption still uses VAD. Sender stalls can restore classified catch-up. After a full 1.2-second separator the client may drop extra classified silence, never pending raw audio. For reply delay, inspect INFO `turn_latency` on the first non-silent frame accepted for playback, not audible onset. `local_speech_end_to_accept_ms` estimates from local speech end corrected for deferred classification (level threshold without WakeLab); `speech_end_to_accept_ms` measures from receipt of the agent end packet. Both use local time.

Compare `mic_queue_at_speech_end_ms` at classification of the last speech block with `mic_queue_ms` at reply acceptance. Like `playback_queue_ms`, these estimate queued client audio, not network or hardware delay. Match `room_tag` (last eight room UUID characters) and `speech_end` (one-based received end count per room) only provisionally: lost boundaries or interruptions can misalign logs. Treat absent values as unknown. Do not collect PCM or transcripts.

Verify the client is online in the GUI. Check available and actual routes. Empty IDs in `[settings]` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known `microphone` and `speaker` IDs (`just client devices`), set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Change preferences via GUI; the client persists them. Idle rescans every minute, not mid-dialogue. With missing audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start from GUI or say “Марина”. Idle PCM stays local. `muted` suppresses input; `volume` (0–1) scales assistant audio only. Neither changes system controls. `aec` uses WebRTC Audio Processing with the selected speaker mix and creates a temporary visible source. `follow_up` is top-level seconds (0 < value ≤ 300). Control loss discards the conversation. For diagnostics `just client run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment; never put it in TOML or logs.
