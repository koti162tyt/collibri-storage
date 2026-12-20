"""
Точка входа модуля collibri-storage.

Каркас повторяет example-module: сигналы, коды выхода, логирование в stdout
с flush, штатный выход по --once. По ТЗ зависимостей нет — только
стандартная библиотека (urllib, json, base64, hashlib).

Под панелью:
    python bot.py
Автономно (для отладки):
    python bot.py --once
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent
if str(MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MODULE_ROOT))

# Кириллица в логи не должна зависеть от кодовой страницы консоли.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

EXIT_OK = 0
EXIT_FAILED = 1


def log(message: str) -> None:
    print(f"[collibri-storage] {message}", flush=True)


class Shutdown:
    def __init__(self) -> None:
        self.requested = False

    def install(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, self._handle)
            except (ValueError, OSError):
                pass

    def _handle(self, signum, frame) -> None:
        log(f"получен сигнал {signum} — останавливаюсь")
        self.requested = True


def main() -> int:
    once = "--once" in sys.argv[1:]

    shutdown = Shutdown()
    shutdown.install()

    server = None
    try:
        import storage
        import web

        # Настройки читаем сразу: если репозиторий не задан — понятная ошибка.
        info = storage.health()
        if info.get("token_set"):
            log(f"хранилище: repo={info.get('repo')}")
        else:
            # Без токена модуль всё равно поднимаем: health и API ответят
            # понятной ошибкой, а супервизор не будет его перезапускать.
            log("ВНИМАНИЕ: STORAGE_GITHUB_TOKEN не задан — "
                "API будет отвечать ошибкой доступа")

        cfg = web.web_config()
        server = web.serve(cfg)

        if once:
            log("режим --once: штатный выход")
            return EXIT_OK

        while not shutdown.requested:
            time.sleep(0.5)

        log("остановлен штатно")
        return EXIT_OK

    except KeyboardInterrupt:
        log("прервано с клавиатуры — штатная остановка")
        return EXIT_OK

    except Exception as error:  # noqa: BLE001
        import traceback

        log(f"фатальная ошибка: {type(error).__name__}: {error}")
        traceback.print_exc()
        return EXIT_FAILED

    finally:
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
