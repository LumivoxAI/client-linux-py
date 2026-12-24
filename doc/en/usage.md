# client-linux-py

[Русский](../ru/usage.md) · [Development](development.md)

Linux voice endpoint: `lumivox-client-linux` (import `lumivox_client_linux`). Setup checks need no devices, models or credentials.

## Install with a Devicelab wheel

Require a build with `Xvf3800Session.check_capture` even without an array. Older wheels with the same version are incompatible.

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

When you interrupt a reply, the client stops playback. It waits for the agent to enter `speaking` again, whether resuming after a false interruption or starting a new reply. A late or missing transition can suppress part or all of the reply. If playback stays silent, stop the conversation and start a new one.

If a conversation stops with `capture_failed`, check `reason` in the terminal or the error in the GUI. A capture queue overflow, microphone restart or lost AEC route interrupts audio. Wait for the routes to recover, then repeat the command. Interrupted audio is not replayed.

Echo cancellation defaults to `aec = true` in `[settings]` for new clients and when the key is missing. A saved `false` stays off across upgrades and restarts. To enable it on an existing client, check **Эхоподавление** in the GUI. Select the output you actually use: its audio is the echo reference.

`"$venv/bin/lumivox-client" devices` lists PipeWire IDs. In `[settings]`, empty `microphone` and `speaker` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known IDs and set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Both default to true. The GUI shows actual routes and saves changes to the client. Idle scans every minute restore preferred devices without interrupting a working conversation. Without audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start in the GUI or say “Марина”. Idle PCM stays local. Audio is admitted only after a grant, microphone subscription and agent readiness. Cold buffer overflow (25 seconds) aborts without replay. `muted` suppresses input; `volume` (0–1) scales assistant speech only. Neither changes system controls. `aec` uses WebRTC Audio Processing with the selected speaker mix and creates a temporary visible source. Route, mute or AEC changes and control loss end the conversation.

After local reply playback, the microphone stays live for another 30 seconds by default. New installations and files missing the key get this value. An existing `follow_up = 5` stays at five seconds. To use the new window, set `follow_up = 30` before the first TOML table (seconds, over 0 through 300).

After a grant the client allows up to 95 seconds for a cold agent to subscribe and become ready. Initial RTC connection is limited to 20 seconds. Waiting in silence does not consume the command budget indefinitely: excess trailing silence is discarded. If new speech cannot fit with the intervening pause, the conversation is cancelled.

The first command waits for admission. To catch up, the client can shorten ongoing silence beyond 1.2 seconds, keeping the lead-in to the next utterance. It does not shorten pauses already enclosed by speech before admission. With WakeLab, short replies that stand out from steady background noise are protected even when the speech detector misses them. Replies indistinguishable from noise can still be lost. Continuous speech or fluctuating noise may postpone catch-up.

Model downloads retain your proxy settings. LiveKit connects directly to the local signaling endpoint, including the pinned TLS bridge. No `NO_PROXY` exception or change to the parent shell is needed.

For diagnostics `"$venv/bin/lumivox-client" run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment, never TOML or logs.

## Owner-only firmware update and recovery

Firmware flashing is destructive and is not routine troubleshooting. It is denied by default. Only an authorized owner should use it with a compatible XVF unit and a live, trusted panel. Normal client operation does not flash. Never unplug or detach the unit during an update.

Only `2.1.0-16k2` ↔ `2.1.1-16k2` is allowed. Stop the client for recovery and use the exact same `--config` and XDG state as the installation. Recovery command: `lumivox-client recover-xvf --microphone ID --confirm-reset`; do not add `-D`. For a flash attempt, explicit opt-in is `lumivox-client run --allow-xvf-flash UNIT:TARGET`; it permits one attempt in that process, not retries. Preflight requires an idle live panel, no detach, the same connection for the 120-second window, UUIDv4 and matching device identity. A settings or route change invalidates authorization, and the panel must confirm. No fallback target is allowed.

Leave ALSA nodes idle; the SDK waits up to 15 seconds for ALSA busy state to clear. If network is lost, keep the unit connected and wait for installation to finish. Do not retry or power-cycle; the result appears on the next hello. The private adjacent `.firmware.json` interlock is not authorization and must not be copied or edited. Saved target profiles include only compatible preferences; there is no cross-profile migration. The SDK receipt is not evidence that real-client flashing has been validated: no real client flash has been validated. Treat firmware and recovery as a hardware risk, not an ordinary install/update.

## Seeed XVF3800

Select the array microphone explicitly and keep external PC speakers selected in `/clients`. Neither array endpoint is picked automatically. Allow the client user read/write access to the selected USB device and read access to its sysfs and ALSA metadata. Devicelab checks the exact build and layout (verified 2.1.0 stereo S16LE 16 kHz). An ambiguous, missing or incompatible bound microphone stops input, not a switch to a different device. Check USB permissions, the selected ID and the format before retrying.

Select a zero-based output slot, not a physical capsule. The client takes only that slot before WebRTC or direct mono capture. Slot 0 is provisional. Changes interrupt a conversation. Compare requested controls with actual readback and the active channel; an error is not confirmation. The client remembers overrides per unit and compatible profile in `client.toml`, including offline changes received on reconnect. Reset clears overrides and restores changed values to the session baseline, not factory defaults. Normal disconnect attempts restoration; unplugging can prevent it. No flash writes. Button samples may miss short presses and do not indicate mute. Unknown physical mute is not an unmute command; software mute stays independent.

The client checks ALSA capture status under `/proc/asound` before admitting the first buffered samples and about once a second thereafter. No test tone is played. On `unhealthy` the client closes its own audio and ends the conversation. It tries the bound microphone again after one second (at most one fast retry per minute), then uses the normal idle rescan. Wait for the active channel and start a new command. If the error persists, check ALSA status access and shared PipeWire graph timing. This check can miss faults between polls and does not certify sound quality.

### Direction diagnostics

With `Xvf3800Session.direction`, a supported array and an updated hub, check the selected device in `/clients`. Even when idle, the client sends estimates about once a second, not audio. `doa` indicates capability, not a current reading. Software mute, physical mute, unknown physical mute, route loss or unavailable readings suppress `direction`. A failed direction read alone does not interrupt capture.

`speech` is firmware activity. `angle_deg` is a speech estimate (0–359°), not speaker identity. `azimuth_deg` (0 to <360°) and `energy` (native `SPENERGY`, not dB) follow beams 1, 2, free, auto. Null means unavailable, not zero. Angles are board-relative; verify orientation with a known source before interpreting them in a room. `age_ms` starts at the client read, not the last settings update. Treat readings aged 3 seconds or more as stale. Direction does not control activation or lighting.

### Conversation lighting

With a compatible ring, Devicelab `Xvf3800Session.set_led` and an updated hub, set **Световая индикация** and brightness (1–100%) online in `/clients`. Default off, 60%. Previously saved values, including 30%, stay unchanged. Changes apply during a conversation and persist per unit and profile, independently of audio controls. Off requests darkness, not a rainbow. Hardware mute takes priority; check the actual state and error separately from the saved switch. LED errors do not stop audio. On `rejected` check the selected unit and config write access, refresh and retry.

Violet rises gradually on accepted wake unless speech takes over. Manual start skips this. A slow violet wave without going dark (4.4 s) means ready after admission. One soft blue band on violet follows microphone level; a rotating sector with a fading tail (3.3 s per turn) means waiting. Two opposing bands follow accepted local playback, not server synthesis or measured room sound. Interruption cuts the reply effect. Normal completion fades out; a conversation failure produces three gentle red pulses of about one second each. Neither animation extends the conversation. The panel may briefly show `unknown`. Disable and disconnect request immediate darkness when reachable.

If readback succeeds but the ring stays dark, check that Devicelab supports WS2812 power control (GPO[3]). Verify visually. After a crash, unplug or power loss the last effect or firmware default may appear until reconnection.

## Turn timing

The household server requests timings on normal `just start`, even without VictoriaMetrics. No client setting is needed. Only a grant with the JSON boolean `telemetry: true` enables reports for that conversation. The client sends the activation UUID, reply/turn/speech IDs, timing and queue estimates, frame gaps, detector, outcome, reason and loss count over the authenticated control WebSocket. No audio, text, fingerprints or credentials are included in these reports. Local logging is independent.

`activation_latency` measures request to grant and grant to admission. The latter includes `rtc_connect_ms`; do not add them. Failed admission yields `not_admitted` and no admission duration. `latency` covers only final replies with three positive IDs. Times are rounded to whole milliseconds; unavailable values are null. Reports can be lost under load or on disconnect and are never retried. `drops` is cumulative per connection, not per report; the last losses may go unseen.

After admission and catch-up, the client sends live microphone audio without waiting for WakeLab. Detection still controls interruption. If sending stalls, the client can switch back to classified audio. Once a full 1.2-second pause has been queued, catch-up can discard extra confirmed silence but keeps all audio still awaiting classification.

Upgrade both peers together. The agent must send numbered `lumivox.user_speech` events and `lumivox.reply` begin and completion or cancellation events. Old unnumbered boundaries no longer extend the listening window. Look for INFO `turn_latency` after the reply outcome, not on the first frame. No audio or text is logged.

- Use `estimated_response_ms` only with `quality=estimated`. It runs from the last detected speech sample in the capture source to the first sampled playback estimate past the first non-silent reply sample. Both timestamps are local. Detection (WakeLab or a manual level threshold), virtual AEC, decoding and progress sampling limit accuracy. For timing only, manual level dips shorter than 320 ms within a single speech window are grouped. This is **not** an observed microphone-to-speaker measurement.
- For `quality=unknown`, check `reason` and `local_reason`. For example, `protected_only` means audio was preserved without a local speech decision, `ambiguous` means the speech boundary was not unique, and `playback_gap` means playback continuity was uncertain. Do not substitute zero. Count estimated replies against server reply attempts, including missing events separately.
- `local_speech_end_to_accept_ms` ends at playback acceptance, not rendering. `speech_end_to_accept_ms` starts on receipt of the agent's speech-end packet. Neither measures network latency.
- `mic_queue_ms` and `playback_queue_ms` estimate client audio waiting to be sent and played at acceptance, excluding device and network latency. Compare `mic_queue_at_speech_end_ms`, sampled when the last speech block was classified, to spot backlog that drained before the reply.
- Within the room (`room_tag` is the last eight UUID characters), match `reply`, `turn` and `speech_end` to the agent logs. These are server IDs, not client packet counts. Zero turn and speech IDs mean no unique link, e.g. a greeting. Never subtract clocks on different hosts.
