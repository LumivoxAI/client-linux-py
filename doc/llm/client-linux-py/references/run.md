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

## Seeed XVF3800

With device permission, explicitly select the microphone in `/clients` and keep PC speakers selected. No automatic selection of XVF endpoints or fallback from a bound array. Require read/write access to that USB device, readable sysfs and ALSA metadata, a unique unit and a supported build (verified 2.1.0 stereo S16LE 16 kHz). On permission, ambiguity or format errors check these prerequisites; do not bypass the binding. Use an updated hub for controls.

Choose a zero-based output slot, not a capsule. Slot 0 is provisional; the selected slot precedes mono capture and WebRTC. Changes end conversations. Check actual channel, readback and errors rather than assuming saved requests succeeded. Host overrides in `client.toml` apply only to that unit/profile after revalidation. Reset clears overrides and restores session baselines, not factory settings. Normal disconnect attempts restoration, unplug may prevent it. Never flash or unmute. Button samples can miss edges and are not mute status. Check hardware and software mute independently.

Check selected-device direction with an updated hub and `Xvf3800Session.direction`. `doa` means capability only. Even idle, expect estimates about once a second unless muted, physical mute is unknown, the route is incomplete or readings fail. Missing `direction` or `age_ms` ≥ 3000 means no fresh estimate. `speech` and `angle_deg` (0–359° during speech) do not identify a person. Beam azimuths (degrees) and raw `SPENERGY` values (not dB) follow 1, 2, free, auto; null is unavailable. Verify board orientation against a known source with permission. Do not infer activation or LED state.

Lighting is independent. Require `Xvf3800Session.set_led` with WS2812 power control (GPO[3]), a capable ring and an updated hub. Online in `/clients`, change **Световая индикация** and 1–100% brightness without interrupting audio (default off, 60%, saved per unit/profile). Existing brightness, including 30%, is preserved; raise it explicitly in a bright room. Check actual state and error; `rejected` means refresh the selection and check config write access before retrying. Hardware mute overrides effects. LED failure does not stop conversation.

With permission, verify visually: gradual violet wake fill (skipped on manual start or immediate input), slow violet breathing without going dark when ready, one blue band reacting to input, rotating tail while waiting, two opposing bands reacting to local playout until drain or interruption. Expect a short fade on normal completion or three soft red pulses on conversation failure (`unknown` briefly); disable and disconnect request immediate darkness. A crash or power cycle may leave an effect or firmware default until reconnection.

Require readable capture status in `/proc/asound`. The client checks ALSA silently before releasing buffered input and roughly once a second thereafter. `unhealthy` stops the conversation and closes local audio. Expect a retry on the bound mic after one second (at most once a minute), then idle rescans. Wait for the active channel and issue a fresh command; no replay. If repeated, check ALSA access and shared PipeWire graph timing. A clean poll does not guarantee clean PCM between checks.

## Owner-only XVF firmware update and recovery

This path is destructive and is not routine troubleshooting. Use it only with owner authorization, a compatible unit and a live, trusted panel. Normal operation never flashes firmware. Never unplug or detach the XVF unit during update. The exact target transition is restricted to `2.1.0-16k2` ↔ `2.1.1-16k2`; do not attempt other versions or profiles.

1. Stop the client and ensure ALSA capture nodes are idle. Keep the same device connection; the SDK waits up to 15 seconds for ALSA busy state to clear, but that is not permission to interrupt another owner or process.
2. In the live panel confirm the target is idle. Leave the client attached and the route/settings unchanged while preflight runs. A route or settings change invalidates authorization.
3. Flashing is denied unless explicitly allowed on the `run` invocation. The exact opt-in form is `lumivox-client run --allow-xvf-flash UNIT:TARGET`; it permits one attempt in that process only. Do not retry or use a fallback target. Authorization is bound to the same connection for 120 seconds and requires a UUIDv4 plus matching device identity. The live panel must confirm the operation.
4. Recovery is a separate operator action: `lumivox-client recover-xvf --microphone ID --confirm-reset`, using the same `--config FILE` (before the subcommand) and same XDG state as the installation. Keep the client stopped. Never add `-D`.

A private adjacent `.firmware.json` interlock protects the workflow; do not copy, edit, disclose or treat it as authorization. If network connectivity drops during installation, keep the unit connected and wait for the install to finish—do not retry, power-cycle or disconnect. The result is reported on the next client hello. A saved target profile carries compatible preferences only; it does not migrate preferences across profiles. An SDK receipt records the requested/result state, not independent proof that real-client flashing has been validated. No real client flash has been validated; account for this explicitly in risk decisions.

## Operation

If playback goes silent after an interruption, distinguish it from microphone failure. Playback waits for the agent to re-enter `speaking`, including after a false interruption. A late or missing transition can suppress part or all of a reply. Stop and start a new conversation if silence persists.

After local reply playback the microphone stays live for 30 seconds by default on new installations or when the key is absent. Existing values, including five seconds, are preserved. To opt in on an existing installation, set `follow_up = 30` before the first TOML table.

The microphone can stay live beyond `follow_up` when the selected ready agent signals user speech in the current conversation. Markers contain no text. A lost end holds for at most 30 seconds from start; a timely end allows up to 15 seconds for the reply. Audible playback restores normal follow-up timing. Stop, mute or disconnect takes priority. For a cut-off turn check `conversation_ended` → `reason`: `expired` is a timeout, `media_failed` an RTC failure, `local_stop` or `remote_stop` an explicit stop.

Keep proxy settings for model downloads. The client bypasses HTTP(S) and ALL proxies for local LiveKit signaling, including the pinned TLS bridge. Do not unset proxies in the parent shell or rely on `NO_PROXY` for the SDK.

For `capture_failed`, check `reason` in the terminal or the GUI error. Queue overflow, microphone restart or loss of the AEC route ends the conversation. Wait for the routes to recover before asking the operator to repeat the command. Never replay partial audio.

New clients and configs missing `[settings].aec` default to PipeWire WebRTC echo cancellation. A saved `aec = false` survives restarts. Use **Эхоподавление** in the GUI to change it. Select the actual playback output as the reference. If audio startup fails with AEC enabled, check the PipeWire echo-cancel module and WebRTC plugin.

Allow up to 95 seconds from grant for cold agent subscription and readiness, including an initial RTC connection limited to 20 seconds. The 25-second PCM limit is independent. Excess trailing silence is dropped, not replayed; speech overflow including internal pauses aborts the conversation.

The first command waits for admission. Allow ongoing silence longer than 1.2 seconds for the client to catch up. Pauses already enclosed by speech before admission stay intact. WakeLab mode protects short replies above steady background noise even if VAD misses them. A reply masked by noise may still be lost. Continuous speech or fluctuating noise can delay catch-up.

Once caught up, live audio bypasses the wait for WakeLab decisions; interruption still uses VAD. Sender stalls can restore classified catch-up. After a full 1.2-second separator the client may drop extra classified silence, never pending raw audio.

Upgrade both peers together. Require numbered `lumivox.user_speech` boundaries (old packets no longer extend listening) and `lumivox.reply` begin and terminal events. Match INFO `turn_latency` after reply completion or cancellation by `room_tag` (last eight UUID characters), `reply`, `turn` and `speech_end` from the agent. Zero turn and speech IDs are unmatched. Never count received packets or subtract host clocks.

For missing hub telemetry check the current grant: only JSON `telemetry: true` enables reports, not `1` or a string. The household server requests them on normal `just start`, even without VictoriaMetrics. No client setting is needed. Timing reports on the authenticated control WebSocket carry timing, IDs, detector, outcomes and counts only, never audio, transcripts, fingerprints or credentials. Expect one `activation_latency` (`rtc_connect_ms` overlaps grant to admission; `not_admitted` has no admission duration) and one `latency` per final reply with positive IDs. Null means unavailable, not zero. Local logs do not prove delivery. Reports are best effort without replay; compare `drops` within one connection, never sum snapshots.

For `quality=estimated`, `estimated_response_ms` spans the last detected speech sample at capture to sampled playback progress past reply onset. WakeLab or level detection, virtual AEC, decoded audio alignment and polling limit precision. For timing only, manual level dips shorter than 320 ms within a single speech window are grouped. It is not observed acoustic timing. For `unknown` inspect `reason` and `local_reason`: `protected_only` means no local speech decision despite retained audio; `ambiguous` means no unique mark. Report coverage against server attempts; never treat missing values as zero. Do not collect PCM or transcripts.

`local_speech_end_to_accept_ms` ends at submission acceptance; `speech_end_to_accept_ms` starts on receipt of the agent end packet. Compare `mic_queue_at_speech_end_ms` at classification with `mic_queue_ms` at acceptance. Like `playback_queue_ms`, these estimate queued client audio, not network or hardware delay.

Verify the client is online in the GUI. Check available and actual routes. Empty IDs in `[settings]` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known `microphone` and `speaker` IDs (`just client devices`), set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Change preferences via GUI; the client persists them. Idle rescans every minute, not mid-dialogue. With missing audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start from GUI or say “Марина”. Idle PCM stays local. `muted` suppresses input; `volume` (0–1) scales assistant audio only. Neither changes system controls. `aec` uses WebRTC Audio Processing with the selected speaker mix and creates a temporary visible source. `follow_up` is top-level seconds (0 < value ≤ 300). Control loss discards the conversation. For diagnostics `just client run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment; never put it in TOML or logs.
