# client-linux-py

[English](../en/usage.md) · [Разработка](development.md)

Голосовой клиент Linux: `lumivox-client-linux` (импорт `lumivox_client_linux`). Проверка установки не требует устройств, моделей или учётных данных.

## Установка из репозитория

Нужны Linux, системный `/usr/bin/python3` (CPython 3.13 или 3.14), Git, [uv](https://docs.astral.sh/uv/) и [just](https://just.systems/). Для автономной установки выбери каталог вне workspace Lumivox:

```sh
git clone https://github.com/LumivoxAI/client-linux-py.git
cd client-linux-py
just postclone
just smoke
just test
```

Если проект уже входит в workspace Lumivox, начни с `just postclone` в каталоге клиента. Рецепты используют отдельное окружение клиента `.venv`. `just smoke` импортирует клиент и три библиотеки и выводит путь к пакету. `just test` проверяет, что установлен один дистрибутив ONNX Runtime и он поддерживает выполнение на CPU для WakeLab. Эти проверки не открывают устройства и не обращаются к серверу ассистента.

## Системные зависимости для звука

Для работы Devicelab со звуком нужны PyGObject и gst-python для той же версии системного Python, GStreamer 1.24+ с плагинами base, good и PipeWire, PipeWire 1.0+ и WirePlumber 0.4.17+. `postclone` делает системные пакеты видимыми, но не устанавливает их. Отдельная проверка привязок:

```sh
.venv/bin/python -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())'
```

Вывод версии подтверждает инициализацию GStreamer, но не доступ к микрофону или динамикам.

## Подключение к хабу устройств v1

В репозитории `lumivox-client` — это `.venv/bin/lumivox-client` или `just client`. Запускай `devices` и `run` только с разрешением на доступ к PipeWire. Получи ID командой `lumivox-client devices`. Создай `~/.config/lumivox/client.toml` в личном каталоге. Замени синтетические ID выбранными идентификаторами, не названиями. Вне loopback для управления и RTC нужен `wss`.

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

1. `lumivox-client id` создаёт UUIDv4 установки без доступа к устройствам. Для другого файла укажи `--config FILE` перед подкомандой. Рядом в `.state.json` хранятся идентификатор, применённые настройки и ревизия. Они имеют приоритет над начальным `[settings]`. Не клонируй настроенную идентичность.
2. Зарегистрируй ID на хабе. Передай уникальный случайный секрет (не менее 32 печатных ASCII-символов) через `LUMIVOX_DEVICE_TOKEN`, а не TOML или аргументы. Нужны хаб, LiveKit SFU и совместимый агент. Ключи сервера клиенту не нужны.
3. `lumivox-client run` включает захват и автоматическое переподключение. Проверь имя и применённые настройки на хабе. `run --activate` запрашивает один разговор при первом подключении. Используй выведенный PID клиента: `kill -USR1 PID` начинает разговор, `kill -USR2 PID` останавливает его локально. Ctrl+C завершает клиент. Без `[wake]` активация только ручная; уровень звука применяется для перебивания, не для активации.

В ожидании PCM остаётся локально. Звук передаётся только после допуска, подписки на микрофон и готовности агента. Буфер холодного старта ограничен 25 секундами, при переполнении разговор отменяется. Окно продолжения (`follow_up`, секунды, больше 0 и до 300) отсчитывается по локальному воспроизведению, не от активации. Mute блокирует вход, громкость меняет только речь ассистента, системные уровни не меняются. Смена маршрута, AEC или mute завершает разговор. AEC требует плагина PipeWire WebRTC; временный источник виден другим приложениям. При обрыве сессия сбрасывается без повтора. При отсутствии связи проверь UUID, токен, ID и адрес хаба. При тайм-ауте локальной сигнализации попробуй убрать переменные прокси HTTP(S)/ALL только у процесса клиента.

## Локальная активация по слову

Добавляй секцию только с доверенным классификатором и откалиброванными параметрами. Замени путь и независимо проверенный SHA-256 файла ONNX. Заранее подготовь в `model_root` файлы `silero-vad/v6.2.1/silero_vad.onnx` и `openwakeword-features/v0.5.1/{melspectrogram,embedding_model}.onnx` через `ensure_silero_vad_model` и `ensure_openwakeword_feature_models` WakeLab. При запуске скачивания нет. Для openWakeWord нужен вход float32 `[1,N,96]` и выход `[1,1]`. Отсчёты при 16 кГц. Значения иллюстрируют схему, не являются настройками для эксплуатации.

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
