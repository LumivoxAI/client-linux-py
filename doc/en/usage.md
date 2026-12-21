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

## Connect to a v1 device hub

`lumivox-client` below is `.venv/bin/lumivox-client` in this checkout (`just client` also works). Only use `devices` and `run` with permission to access PipeWire. Run `lumivox-client devices` to list IDs. Create `~/.config/lumivox/client.toml` in a private directory. Replace the synthetic IDs with the selected IDs, not display names. Use `wss` outside loopback for both control and RTC.

```toml
name = "Desk"
url = "ws://127.0.0.1:17433"
follow_up = 5.0

[settings]
microphone = "lumivox.isolated.mic"
speaker = "lumivox.isolated.speaker"
muted = false
volume = 1.0
aec = false
```

1. `lumivox-client id` initializes an installation UUIDv4 without opening devices. Use `--config FILE` before the subcommand for a different installation. The adjacent `.state.json` file stores identity, last applied settings and revision; these override initial `[settings]`. Never clone provisioned state.
2. Register this ID with the hub and supply the matching unique random secret (at least 32 printable ASCII characters) via `LUMIVOX_DEVICE_TOKEN`, not TOML or arguments. Start the hub, LiveKit SFU and compatible agent. The client needs no server API secret.
3. `lumivox-client run` starts capture and reconnects automatically. Check the hub for the online name and applied settings. `run --activate` requests one manual conversation on initial connection. Send `kill -USR1 PID` to activate or `kill -USR2 PID` to stop locally using the printed client PID. Ctrl+C exits. Without `[wake]` activation is manual only; energy detection is used for interruption, not as a wake word.

Idle PCM stays local. Only a matching grant, subscribed microphone and ready agent admit audio. The cold-start buffer is limited to 25 seconds; overflow aborts, never replays. Follow-up (`follow_up`, seconds, over 0 through 300) uses local playback timing, not the wake timestamp. Mute suppresses input; volume scales assistant speech only. Neither changes system controls. Changing routes, AEC or mute ends the conversation. AEC needs the PipeWire WebRTC plugin; its temporary source is visible to other applications. Connection loss discards the session. If offline, check the UUID/token pair, device IDs and hub address. For loopback signaling timeouts try removing HTTP(S)/ALL proxy variables only from the client process.

## Optional local wake

Append the following only with a trusted classifier and calibrated policy. Replace the classifier path and digest with the independently verified SHA-256 of that ONNX file. Pre-provision `silero-vad/v6.2.1/silero_vad.onnx` and `openwakeword-features/v0.5.1/{melspectrogram,embedding_model}.onnx` under `model_root` using WakeLab’s `ensure_silero_vad_model` and `ensure_openwakeword_feature_models`. No downloads at startup. The openWakeWord classifier must accept float32 `[1,N,96]` and produce `[1,1]`. Sample counts are at 16 kHz. These numbers illustrate the schema, not deployment defaults.

```toml
[wake]
classifier_path = "/opt/voice/models/hey-lumi.onnx"
classifier_sha256 = "<trusted-lowercase-sha256>"
model_root = "/var/cache/lumivox/models"
max_retained_audio_samples = 160000
[wake.vad]
speech_threshold = 0.5
silence_threshold = 0.35
minimum_speech_samples = 4000
minimum_silence_samples = 1600
left_padding_samples = 480
right_padding_samples = 480
[wake.wake_policy]
score_threshold = 0.4
consecutive_score_count = 3
silence_bridge_samples = 8000
pre_roll_samples = 24000
```
