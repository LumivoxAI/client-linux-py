# client-linux-py

[Русская версия](doc/ru/usage.md)

Linux Python client for the [Lumivox](https://github.com/LumivoxAI) voice assistant. The project is set up for development with Core (logging), Devicelab (audio I/O) and WakeLab (voice activity and wake-word detection).

[Install with a verified Devicelab 0.2.0 wheel](doc/en/usage.md#install-with-a-devicelab-wheel) and prepare the local Marina model. With permission to open devices, run `"$venv/bin/lumivox-client" run` in a terminal. The client generates its identity and TOML, discovers the hub, and asks you to compare six digits with the server GUI. Approve on both sides only if they match. Once connected it opens the default microphone and speakers; automatic fallback is enabled independently for both. Idle audio stays local. Use the GUI or say “Марина” to start a conversation.

`just start` and `lumivox-client run` show human-readable logs in a terminal. Redirect stdout for one JSON object per log event. The PID and pairing prompts remain plain text.

After admission and catch-up, live microphone audio no longer waits for WakeLab speech decisions. See [turn timing](doc/en/usage.md#turn-timing) for the `turn_latency` INFO event and the difference between playback acceptance and audible sound.

If the terminal reports invalid UTF-8, the client discarded that answer. Check the code again and enter `y` or `yes` only if it matches. The three-minute pairing deadline does not restart.

Model downloads can use your proxy. Local LiveKit signaling connects directly, including when using the pinned TLS bridge. No shell changes are needed.

Devicelab WebRTC echo cancellation is on for new clients and when `[settings]` lacks `aec`. A saved `aec = false` stays off. Use the GUI to change it.

A cold agent can take up to 95 seconds to become ready after admission. The local command buffer remains limited to 25 seconds of PCM. If the microphone falls behind, the client catches up during long silences and protects short replies that stand out from background noise.

After a reply, the microphone stays live for another **30 seconds** by default. Existing values are preserved. To use the new window on an older installation, set `follow_up = 30` at the top of `client.toml`, before any table.

The active agent can extend listening if it hears speech missed locally. This separate hold lasts up to 30 seconds from speech start if the end signal is lost, or up to 15 seconds after speech ends while waiting for a reply. Stop, mute and disconnection take priority.

If `capture_failed` appears, check `reason` in the terminal. The client ends the interrupted conversation rather than sending incomplete audio.

The `lumivox-client-linux` distribution provides `lumivox-client` and the `lumivox_client_linux` package. The wheel installation needs neither Rust nor GI. Keep an old `.venv` separate. `just start` is for [source development](doc/en/development.md) with Rust and a native Devicelab lock, not the standalone legacy Git pin.

| Guide | English | Русский |
| --- | --- | --- |
| Setup and usage | [Usage](doc/en/usage.md) | [Использование](doc/ru/usage.md) |
| Workspace, checks and builds | [Development](doc/en/development.md) | [Разработка](doc/ru/development.md) |

[Agent skill](doc/llm/client-linux-py/SKILL.md)
