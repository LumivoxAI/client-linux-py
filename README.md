# client-linux-py

[Русская версия](doc/ru/usage.md)

Linux Python client for the [Lumivox](https://github.com/LumivoxAI) voice assistant. The project is set up for development with Core (logging), Devicelab (audio I/O) and WakeLab (voice activity and wake-word detection).

With the [Linux prerequisites and local Marina model](doc/en/usage.md), run `just start` in a terminal. The client generates its identity and TOML, discovers the hub, and asks you to compare six digits with the server GUI. Approve on both sides only if they match. Once connected it opens the default microphone and speakers; automatic fallback is enabled independently for both. Idle audio stays local. Use the GUI or say “Марина” to start a conversation.

If the terminal reports invalid UTF-8, the client discarded that answer. Check the code again and enter `y` or `yes` only if it matches. The three-minute pairing deadline does not restart.

Model downloads can use your proxy. Local LiveKit signaling connects directly, including when using the pinned TLS bridge. No shell changes are needed.

PipeWire WebRTC echo cancellation is on for new clients and when `[settings]` lacks `aec`. A saved `aec = false` stays off. Use the GUI to change it.

A cold agent can take up to 95 seconds to become ready after admission. The local command buffer remains limited to 25 seconds of PCM.

During a live conversation, the active agent can report speech missed locally. The microphone stays live for up to 30 seconds from speech start if the end signal is lost, or up to 15 seconds after speech ends while waiting for a reply. Stop, mute and disconnection take priority.

If `capture_failed` appears, check `reason` in the terminal. The client ends the interrupted conversation rather than sending incomplete audio.

For device-free setup use `just postclone` and `just smoke`. The `lumivox-client-linux` distribution provides `lumivox-client` and the `lumivox_client_linux` package.

| Guide | English | Русский |
| --- | --- | --- |
| Setup and usage | [Usage](doc/en/usage.md) | [Использование](doc/ru/usage.md) |
| Workspace, checks and builds | [Development](doc/en/development.md) | [Разработка](doc/ru/development.md) |

[Agent skill](doc/llm/client-linux-py/SKILL.md)
