# client-linux-py

[English](../en/usage.md) · [Разработка](development.md)

Клиент голосового ассистента Lumivox для Linux на Python. Уже можно установить пакет и проверить зависимости: Core для логирования, Devicelab для аудиоввода и вывода, WakeLab для определения речевой активности и слова активации. Команды запуска, протокола связи с сервером, аудиосессии и настройки активации пока нет. Учётные данные и модели не нужны.

## Установка из репозитория

Нужны Linux, системный `/usr/bin/python3` (CPython 3.13 или 3.14), Git, [uv](https://docs.astral.sh/uv/) и [just](https://just.systems/). Для автономной установки выбери каталог вне workspace Lumivox:

```sh
git clone https://github.com/LumivoxAI/client-linux-py.git
cd client-linux-py
just postclone
just smoke
just test
```

Если проект уже входит в workspace Lumivox, начни с `just postclone` в каталоге клиента. Окружение там общее. `just smoke` импортирует клиент и три библиотеки и выводит путь к пакету. `just test` проверяет, что установлен один дистрибутив ONNX Runtime и он поддерживает выполнение на CPU для WakeLab. Эти проверки не открывают устройства и не обращаются к серверу ассистента.

## Системные зависимости для звука

Для работы Devicelab со звуком нужны PyGObject и gst-python для той же версии системного Python, GStreamer 1.24+ с плагинами base, good и PipeWire, PipeWire 1.0+ и WirePlumber 0.4.17+. `postclone` делает системные пакеты видимыми, но не устанавливает их. Отдельная проверка привязок:

```sh
uv run --locked python -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())'
```

Вывод версии подтверждает инициализацию GStreamer, но не доступ к микрофону или динамикам.
