"""
HTTP-API модуля collibri-storage.

Вызывается через link.call (или через прокси панели /m/collibri-storage/...).
Слушает только локальный порт PANEL_MODULE_PORT на 127.0.0.1.

Ответы — JSON; ошибки — {"error": "..."} с кодом 4xx/5xx.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import storage
from storage import StorageError

DEFAULT_WEB_PORT = int(os.getenv("STORAGE_WEB_PORT") or 8091)

# Счётчики: сбрасываются при перезапуске модуля.
_stats_lock = threading.Lock()
_stats = {
    "uploaded": 0,
    "downloaded": 0,
    "errors": 0,
    "last_error": None,
}


def log(message: str) -> None:
    print(f"[collibri-storage] {message}", flush=True)


def _bump(field: str, error: str | None = None) -> None:
    with _stats_lock:
        _stats[field] = _stats.get(field, 0) + 1
        if error is not None:
            _stats["last_error"] = error


def stats_snapshot() -> dict:
    with _stats_lock:
        return dict(_stats)


def web_config() -> dict:
    raw_port = (os.getenv("PANEL_MODULE_PORT") or "").strip()
    port = int(raw_port) if raw_port.isdigit() else DEFAULT_WEB_PORT

    return {
        "host": (os.getenv("PANEL_MODULE_HOST") or "127.0.0.1").strip(),
        "port": port,
        "key": (os.getenv("PANEL_MODULE_KEY") or "").strip(),
        "public_path": (os.getenv("PANEL_PUBLIC_PATH") or "").strip() or "/",
    }


# ============================================================
# ОБРАБОТЧИК
# ============================================================
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CollibriStorage/1.0"

    def log_message(self, *args):
        pass

    # ---------- ответы ----------

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json(self) -> dict:
        length_raw = self.headers.get("Content-Length") or "0"
        try:
            length = int(length_raw)
        except ValueError:
            length = 0

        if length <= 0:
            return {}

        body = self.rfile.read(length)
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise StorageError(400, "тело не JSON") from None

        if not isinstance(data, dict):
            raise StorageError(400, "нужен JSON-объект")
        return data

    # ---------- маршруты ----------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/health":
                self._send_json(200, storage.health())
                return

            if path == "/stats":
                snap = stats_snapshot()
                self._send_json(200, {
                    "ok": True,
                    "uploaded": snap["uploaded"],
                    "downloaded": snap["downloaded"],
                    "errors": snap["errors"],
                    "last_error": snap["last_error"],
                })
                return

            if path == "/list":
                prefix = (query.get("prefix") or [""])[0]
                files = storage.list_files(prefix)
                self._send_json(200, {"ok": True, "files": files})
                return

            if path == "/download":
                target = (query.get("path") or [""])[0]
                result = storage.download(target)
                _bump("downloaded")
                self._send_json(200, {
                    "ok": True,
                    "path": result["path"],
                    "content_b64": base64.b64encode(result["content"]).decode("ascii"),
                    "size": result["size"],
                    "sha256": result["sha256"],
                    "sha": result.get("sha"),
                })
                return

            if path == "/metadata":
                target = (query.get("path") or [""])[0]
                meta = storage.metadata(target)
                self._send_json(200, {"ok": True, **meta})
                return

            self._error(404, "нет такого пути")

        except StorageError as e:
            _bump("errors", e.message)
            self._error(e.status, e.message)
        except Exception as e:  # noqa: BLE001
            log(f"ошибка GET {path}: {type(e).__name__}: {e}")
            _bump("errors", str(e))
            self._error(500, f"внутренняя ошибка: {type(e).__name__}: {e}")

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/upload":
                data = self._read_json()
                target = data.get("path")
                content_b64 = data.get("content_b64")

                if not isinstance(content_b64, str):
                    raise StorageError(400, "нужен content_b64")

                try:
                    content = base64.b64decode(content_b64, validate=True)
                except (ValueError, TypeError):
                    raise StorageError(400, "content_b64 не base64") from None

                result = storage.upload(
                    target,
                    content,
                    message=data.get("message"),
                    sha256_expected=data.get("sha256"),
                )
                _bump("uploaded")
                self._send_json(200, {"ok": True, **result})
                return

            self._error(404, "нет такого пути")

        except StorageError as e:
            _bump("errors", e.message)
            self._error(e.status, e.message)
        except Exception as e:  # noqa: BLE001
            log(f"ошибка POST {path}: {type(e).__name__}: {e}")
            _bump("errors", str(e))
            self._error(500, f"внутренняя ошибка: {type(e).__name__}: {e}")

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/delete":
                target = (query.get("path") or [""])[0]
                result = storage.delete(target)
                self._send_json(200, {"ok": True, **result})
                return

            self._error(404, "нет такого пути")

        except StorageError as e:
            _bump("errors", e.message)
            self._error(e.status, e.message)
        except Exception as e:  # noqa: BLE001
            log(f"ошибка DELETE {path}: {type(e).__name__}: {e}")
            _bump("errors", str(e))
            self._error(500, f"внутренняя ошибка: {type(e).__name__}: {e}")


class StorageServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(config: dict) -> StorageServer:
    server = StorageServer((config["host"], config["port"]), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="storage-web")
    thread.start()
    log(
        f"HTTP слушает http://{config['host']}:{config['port']}"
        + (f" (публичный путь {config['public_path']})" if config["public_path"] else "")
    )
    return server
