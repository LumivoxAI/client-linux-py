# client-linux-py

[Русский](../ru/usage.md) · [Development](development.md)

Linux voice endpoint: `lumivox-client-linux` (import `lumivox_client_linux`). Setup checks need no devices, models or credentials.

## Install with a Devicelab wheel

Use a client checkout on Linux x86_64 with `/usr/bin/python3` (CPython 3.13 or 3.14), Git, [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/). Obtain a trusted Devicelab 0.2.0 wheel (`cp313-abi3`) and its SHA-256 from the producer. Install its runtime libraries (PipeWire, WebRTC Audio Processing, SpeexDSP and libsndfile) and run WirePlumber for audio. No local Rust, GStreamer or PyGObject required.

Upgrading? Stop the old client. Keep its `.venv`, TOML and adjacent credentials intact. Use the same configuration with the new executable; no reset or re-pairing is needed.

Set `wheel` to the file path, `sha256` to the expected digest and `venv` to a **new absolute directory** under an existing parent, not `.venv`. From the checkout:

```sh
just wheel-install "$wheel" "$sha256" "$venv"
"$venv/bin/lumivox-client" --help
```

Standalone uses the existing lock except for Devicelab: it skips the legacy Git package and installs the verified wheel. Core and WakeLab require Git access or cache. In the Lumivox workspace the installer uses sibling Core and WakeLab and resolves CPU ONNX Runtime independently of the parent lock. Neither mode edits a lock. Check the printed import paths and verified extension inside `venv`.

Launch directly without syncing this environment. `just start` is for [source development](development.md) only. Source bootstrap refuses a lock that still pins Devicelab 0.1.0. For upgrades install into another new directory.

## First start and pairing

With device permission and the local model ready, run `"$venv/bin/lumivox-client" run` in a terminal. The client and server may start in either order. For initialization without audio use `"$venv/bin/lumivox-client" id`. Put `--config FILE` before a subcommand for a different installation. Only one instance per config. Stop with Ctrl+C before editing.

`just start` and `lumivox-client run` log at INFO and above. When stdout is a terminal, logs are formatted for reading. A pipe or file gets one JSON object per log event. The PID and pairing prompts are plain text, so not every line is JSON.

1. A new `$XDG_CONFIG_HOME/lumivox/client.toml` (default `~/.config/lumivox/client.toml`) gets a UUIDv4, hostname, preferences and local wake configuration. An existing `.state.json` migrates its identity, applied settings and revision into TOML once. Never clone the identity or credentials.
2. The default **Marina** classifier is not bundled. The approved local file is `/home/rean/projects/lumivox_ai/data/model/oww/marina/v2/marina_dnn_ex1000_64.onnx`, SHA-256 `277fe873654cdf40f8c8bc8a033fa941cc6fecad6d7edb805f416f0027287384`. If installed elsewhere, change `wake.classifier_path` after `id`. For another trusted openWakeWord model (float32 `[1,N,96]` to `[1,1]`), supply its independently verified `classifier_sha256` and calibrate the generated policy (16 kHz samples). WakeLab verifies Silero v6.2.1 and openWakeWord features v0.5.1 in `wake.model_root` (default `~/.cache/lumivox/models`, respects `XDG_CACHE_HOME`). Shared local assets are copied; missing dependencies are downloaded before capture. For manual-only remove `[wake]` and its subtables. Existing files without wake stay manual.
3. Allow IPv4 mDNS `_lumivox._tcp.local.` (UDP 5353), hub WSS (normally TCP 17433), RTC WSS (TCP 17434) and the server's media ports. With multicast blocked set top-level `url = "wss://192.0.2.1:17433"` using your actual address. Empty `url` tries the last authenticated `last_url` then discovery. An explicit URL disables discovery.
4. Compare the six digits in the terminal with the pending client in the trusted server GUI. **Only on a match** type `y` and Enter and approve in the GUI. A private adjacent `.credentials.json` holds the bearer and certificate pin. On reconnect the client checks the pin before authorization; RTC signaling uses the same pin through a temporary loopback bridge. Check online status in the GUI. Use the same launch command without re-enrollment.

If you see `Invalid UTF-8`, the entire line was discarded. Recheck the code and enter `y` or `yes` only if it matches. Enter alone declines. Retrying does not extend the three-minute deadline.

Refuse mismatches. For a known certificate replacement, lost credentials, or interrupted pairing after GUI approval, revoke the record in the GUI, run `"$venv/bin/lumivox-client" reset`, then pair again. Reset keeps UUID and settings.

## Routes and conversation

**The microphone can stay live beyond `follow_up`.** During an active conversation only the selected ready agent can signal that it hears you. It sends start/end markers, not text. If the end marker is lost, the extra hold expires 30 seconds after start. After a timely end, the client allows up to 15 seconds for the reply. Audible playback returns to normal `follow_up` timing. Stop, mute or disconnect overrides either hold. Check `conversation_ended.reason` in the terminal: `expired` indicates timeout, `media_failed` an RTC error, `local_stop` or `remote_stop` an explicit stop.

If a conversation stops with `capture_failed`, check `reason` in the terminal or the error in the GUI. A capture queue overflow, microphone restart or lost AEC route interrupts audio. Wait for the routes to recover, then repeat the command. Interrupted audio is not replayed.

Echo cancellation defaults to `aec = true` in `[settings]` for new clients and when the key is missing. A saved `false` stays off across upgrades and restarts. To enable it on an existing client, check **Эхоподавление** in the GUI. Select the output you actually use: its audio is the echo reference.

`"$venv/bin/lumivox-client" devices` lists PipeWire IDs. In `[settings]`, empty `microphone` and `speaker` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known IDs and set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Both default to true. The GUI shows actual routes and saves changes to the client. Idle scans every minute restore preferred devices without interrupting a working conversation. Without audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start in the GUI or say “Марина”. Idle PCM stays local. Audio is admitted only after a grant, microphone subscription and agent readiness. Cold buffer overflow (25 seconds) aborts without replay. `muted` suppresses input; `volume` (0–1) scales assistant speech only. Neither changes system controls. `aec` uses WebRTC Audio Processing with the selected speaker mix and creates a temporary visible source. Route, mute or AEC changes and control loss end the conversation.

After local reply playback, the microphone stays live for another 30 seconds by default. New installations and files missing the key get this value. An existing `follow_up = 5` stays at five seconds. To use the new window, set `follow_up = 30` before the first TOML table (seconds, over 0 through 300).

After a grant the client allows up to 95 seconds for a cold agent to subscribe and become ready. Initial RTC connection is limited to 20 seconds. Waiting in silence does not consume the command budget indefinitely: excess trailing silence is discarded. If new speech cannot fit with the intervening pause, the conversation is cancelled.

The first command waits for admission. To catch up, the client can shorten ongoing silence beyond 1.2 seconds, keeping the lead-in to the next utterance. It does not shorten pauses already enclosed by speech before admission. With WakeLab, short replies that stand out from steady background noise are protected even when the speech detector misses them. Replies indistinguishable from noise can still be lost. Continuous speech or fluctuating noise may postpone catch-up.

Model downloads retain your proxy settings. LiveKit connects directly to the local signaling endpoint, including the pinned TLS bridge. No `NO_PROXY` exception or change to the parent shell is needed.

For diagnostics `"$venv/bin/lumivox-client" run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment, never TOML or logs.

## Turn timing

After admission and catch-up, the client sends live microphone audio without waiting for WakeLab. Detection still controls interruption. If sending stalls, the client can switch back to classified audio. Once a full 1.2-second pause has been queued, catch-up can discard extra confirmed silence but keeps all audio still awaiting classification.

Look for `turn_latency` at INFO on the first non-silent reply frame accepted for playback. This is **not** the time sound reaches the speaker. No text or audio is logged.

- `local_speech_end_to_accept_ms` estimates the wait from the last local speech sample, correcting for delayed WakeLab decisions. Manual-only mode uses a level threshold. Capture buffering and detection errors can affect the estimate.
- `speech_end_to_accept_ms` measures from receipt of the server’s speech-end packet on the same local clock. It is not a network latency measurement.
- `mic_queue_ms` and `playback_queue_ms` estimate client audio waiting to be sent and played at acceptance, excluding device and network latency. Compare `mic_queue_at_speech_end_ms`, sampled when the last speech block was classified, to spot backlog that drained before the reply.
- Match `room_tag` (last eight room UUID characters) and `speech_end` (received end packets counted from one per room) with server logs only as a hint. Missing boundaries or interruptions can break the match. Missing measurements are unknown, not zero.
