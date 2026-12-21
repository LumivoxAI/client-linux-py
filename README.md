# client-linux-py

[Русская версия](doc/ru/usage.md)

Linux Python client for the [Lumivox](https://github.com/LumivoxAI) voice assistant. The project is set up for development with Core (logging), Devicelab (audio I/O) and WakeLab (voice activity and wake-word detection).

The `lumivox-client-linux` distribution provides `lumivox-client` and the `lumivox_client_linux` package. Configure `~/.config/lumivox/client.toml` for the v1 device hub. Manual or local wake activation requests access to a LiveKit room; idle microphone audio stays local. This prototype requires explicit device selection. Start with `just postclone` and `just smoke` for a device-free installation check.

| Guide | English | Русский |
| --- | --- | --- |
| Setup and usage | [Usage](doc/en/usage.md) | [Использование](doc/ru/usage.md) |
| Workspace, checks and builds | [Development](doc/en/development.md) | [Разработка](doc/ru/development.md) |

[Agent skill](doc/llm/client-linux-py/SKILL.md)
