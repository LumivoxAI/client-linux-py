# client-linux-py

[Русский](../ru/usage.md) · [Development](development.md)

Linux voice endpoint: `lumivox-client-linux` (import `lumivox_client_linux`). Setup checks need no devices, models or credentials.

## Install from a checkout

Use Linux with system `/usr/bin/python3` (CPython 3.13 or 3.14), Git, [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/). For a standalone install, choose a directory outside the Lumivox workspace:

```sh
git clone https://github.com/LumivoxAI/client-linux-py.git
cd client-linux-py
just postclone
just smoke
just test
```

In an existing Lumivox checkout start at `just postclone` from the client directory. Recipes use a client-only `.venv`. `just smoke` imports the client and all three libraries and prints the package path. `just test` checks that a single ONNX Runtime distribution supplies CPU execution for WakeLab. Neither opens devices nor contacts an assistant server.

## Linux audio prerequisites

For Devicelab audio operations, install PyGObject and gst-python for the same system Python, GStreamer 1.24+ with base, good and PipeWire plugins, PipeWire 1.0+ and WirePlumber 0.4.17+. `postclone` exposes system packages; it does not install OS dependencies. Check the bindings separately:

```sh
.venv/bin/python -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())'
```

A version string confirms binding initialization, not microphone or playback access.

## First start and pairing

With permission to open audio devices, run **`just start`** in a terminal. It bootstraps or syncs the checkout’s own environment. The client and server may start in either order. For initialization without audio run `just postclone` then `just client id`. `just client` invokes `.venv/bin/lumivox-client`; put `--config FILE` before a subcommand for a different installation. Only one instance per config. Stop with Ctrl+C before editing.

1. A new `$XDG_CONFIG_HOME/lumivox/client.toml` (default `~/.config/lumivox/client.toml`) gets a UUIDv4, hostname, preferences and local wake configuration. An existing `.state.json` migrates its identity, applied settings and revision into TOML once. Never clone the identity or credentials.
2. The default **Marina** classifier is not bundled. The approved local file is `/home/rean/projects/lumivox_ai/data/model/oww/marina/v2/marina_dnn_ex1000_64.onnx`, SHA-256 `277fe873654cdf40f8c8bc8a033fa941cc6fecad6d7edb805f416f0027287384`. If installed elsewhere, change `wake.classifier_path` after `id`. For another trusted openWakeWord model (float32 `[1,N,96]` to `[1,1]`), supply its independently verified `classifier_sha256` and calibrate the generated policy (16 kHz samples). WakeLab verifies Silero v6.2.1 and openWakeWord features v0.5.1 in `wake.model_root` (default `~/.cache/lumivox/models`, respects `XDG_CACHE_HOME`). Shared local assets are copied; missing dependencies are downloaded before capture. For manual-only remove `[wake]` and its subtables. Existing files without wake stay manual.
3. Allow IPv4 mDNS `_lumivox._tcp.local.` (UDP 5353), hub WSS (normally TCP 17433), RTC WSS (TCP 17434) and the server's media ports. With multicast blocked set top-level `url = "wss://192.0.2.1:17433"` using your actual address. Empty `url` tries the last authenticated `last_url` then discovery. An explicit URL disables discovery.
4. Compare the six digits in the terminal with the pending client in the trusted server GUI. **Only on a match** type `y` and Enter and approve in the GUI. A private adjacent `.credentials.json` holds the bearer and certificate pin. On reconnect the client checks the pin before authorization; RTC signaling uses the same pin through a temporary loopback bridge. Check online status in the GUI. Repeat `just start` without re-enrollment.

If you see `Invalid UTF-8`, the entire line was discarded. Recheck the code and enter `y` or `yes` only if it matches. Enter alone declines. Retrying does not extend the three-minute deadline.

Refuse mismatches. For a known certificate replacement, lost credentials, or interrupted pairing after GUI approval, revoke the record in the GUI, run `just client reset`, then pair again. Reset keeps UUID and settings.

## Routes and conversation

**The microphone can stay live beyond `follow_up`.** During an active conversation only the selected ready agent can signal that it hears you. It sends start/end markers, not text. If the end marker is lost, the extra hold expires 30 seconds after start. After a timely end, the client allows up to 15 seconds for the reply. Audible playback returns to normal `follow_up` timing. Stop, mute or disconnect overrides either hold. Check `conversation_ended.reason` in the terminal: `expired` indicates timeout, `media_failed` an RTC error, `local_stop` or `remote_stop` an explicit stop.

If a conversation stops with `capture_failed`, check `reason` in the terminal or the error in the GUI. A capture queue overflow, microphone restart or lost AEC route interrupts audio. Wait for the routes to recover, then repeat the command. Interrupted audio is not replayed.

Echo cancellation defaults to `aec = true` in `[settings]` for new clients and when the key is missing. A saved `false` stays off across upgrades and restarts. To enable it on an existing client, check **Эхоподавление** in the GUI. Select the output you actually use: its audio is the echo reference.

`just client devices` lists PipeWire IDs. In `[settings]`, empty `microphone` and `speaker` independently take and persist the system default or the sole available device. Missing preferences temporarily use those rules without rewriting the preferred IDs. **Another mic can capture audio.** For sensitive rooms specify known IDs and set `microphone_fallback = false` and/or `speaker_fallback = false` before starting. Both default to true. The GUI shows actual routes and saves changes to the client. Idle scans every minute restore preferred devices without interrupting a working conversation. Without audio the client stays online but cannot activate. Check PipeWire, WirePlumber and the selected IDs.

Start in the GUI or say “Марина”. Idle PCM stays local. Audio is admitted only after a grant, microphone subscription and agent readiness. Cold buffer overflow (25 seconds) aborts without replay. Top-level `follow_up` (seconds, over 0 through 300) uses local playback timing. `muted` suppresses input; `volume` (0–1) scales assistant speech only. Neither changes system controls. `aec` needs PipeWire WebRTC and creates a temporary visible source. Route, mute or AEC changes and control loss end the conversation.

After a grant the client allows up to 95 seconds for a cold agent to subscribe and become ready. Initial RTC connection is limited to 20 seconds. Waiting in silence does not consume the command budget indefinitely: excess trailing silence is discarded. If new speech cannot fit with the intervening pause, the conversation is cancelled.

Model downloads retain your proxy settings. LiveKit connects directly to the local signaling endpoint, including the pinned TLS bridge. No `NO_PROXY` exception or change to the parent shell is needed.

For diagnostics `just client run --activate` requests one manual start; `kill -USR1 PID` starts and `kill -USR2 PID` stops a conversation. Only for explicit loopback `ws://127.0.0.1:17433` use a matching preregistered `LUMIVOX_DEVICE_TOKEN` (32+ printable ASCII characters) in the process environment, never TOML or logs.
