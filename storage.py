"""
Бэкенд хранилища: GitHub Contents API.

Только стандартная библиотека (urllib, json, base64, hashlib) — по ТЗ
никаких requests/PyGithub.

Хранилище — отдельный приватный репозиторий (STORAGE_REPO). Путь
логического файла равен пути в репозитории.

Токен читается только из окружения и нигде не печатается.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import quote

API = "https://api.github.com"
TIMEOUT = 90.0

# Допустимые символы пути: буквы, цифры, точка, подчёркивание, дефис, слэш.
_PATH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


class StorageError(RuntimeError):
    """Ошибка хранилища с HTTP-кодом для ответа API."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ============================================================
# НАСТРОЙКИ
# ============================================================
def repo_slug() -> str:
    """owner/repo из STORAGE_REPO."""
    raw = (os.getenv("STORAGE_REPO") or "").strip().strip("/")
    if "/" not in raw:
        raise StorageError(500, "STORAGE_REPO должен быть вида owner/repo")
    owner, repo = raw.split("/", 1)
    if not owner or not repo:
        raise StorageError(500, "STORAGE_REPO должен быть вида owner/repo")
    return f"{owner}/{repo}"


def branch() -> str:
    return (os.getenv("STORAGE_BRANCH") or "main").strip() or "main"


def max_bytes() -> int:
    raw = (os.getenv("STORAGE_MAX_BYTES") or "").strip()
    try:
        value = int(raw) if raw else 10485760
    except ValueError:
        value = 10485760
    return max(1, value)


def github_token() -> str:
    return (os.getenv("STORAGE_GITHUB_TOKEN") or "").strip()


# ============================================================
# ВАЛИДАЦИЯ ПУТИ
# ============================================================
def validate_path(path: object) -> str:
    """Проверяет путь файла в репозитории.

    Разрешены только [A-Za-z0-9._/-], без «..», без ведущего «/»,
    без двойных «//». Иначе 400.
    """
    if not isinstance(path, str) or not path:
        raise StorageError(400, "нужен path")

    if path.startswith("/"):
        raise StorageError(400, "path не должен начинаться с /")
    if "//" in path:
        raise StorageError(400, "path не должен содержать //")
    if ".." in path.split("/"):
        raise StorageError(400, "path не должен содержать ..")

    for part in path.split("/"):
        if part in ("", "."):
            raise StorageError(400, "path содержит пустой или '. ' сегмент")

    if not _PATH_RE.match(path):
        raise StorageError(400, "path содержит недопустимые символы")

    return path


# ============================================================
# HTTP К GITHUB
# ============================================================
def _request(
    method: str,
    url: str,
    *,
    raw: bool = False,
    body: dict | None = None,
    accept: str = "application/vnd.github+json",
) -> tuple[int, bytes, dict]:
    """Один HTTP-запрос к GitHub. Возвращает (статус, тело, заголовки).

    Никогда не печатает токен: он уходит только в заголовок Authorization.
    """
    token = github_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "User-Agent": "collibri-storage",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
            payload = resp.read()
            return resp.status, payload, dict(resp.headers)
    except urllib.error.HTTPError as e:
        payload = e.read()
        return e.code, payload, dict(e.headers or {})
    except urllib.error.URLError as e:
        raise StorageError(502, f"GitHub недоступен: {e.reason}") from None
    except TimeoutError:
        raise StorageError(504, "GitHub не ответил вовремя") from None
    except OSError as e:
        raise StorageError(502, f"сетевая ошибка: {e}") from None


def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {github_token()}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "collibri-storage",
    }


def _check_access() -> None:
    """Проверяет, что токен задан. Ничего не печатает."""
    if not github_token():
        raise StorageError(500, "нет доступа к хранилищу: STORAGE_GITHUB_TOKEN не задан")


def _contents_url(path: str, *, raw: bool = False) -> str:
    quoted = quote(path, safe="/")
    return f"{API}/repos/{repo_slug()}/contents/{quoted}"


def _explain(status: int, payload: bytes) -> str:
    """Человеческая ошибка по коду GitHub."""
    try:
        data = json.loads(payload.decode("utf-8", "replace"))
        detail = data.get("message") if isinstance(data, dict) else None
    except ValueError:
        detail = None

    if status in (401, 403):
        return "нет доступа к хранилищу"
    if status == 404:
        return "not found"
    if status == 409:
        return "конфликт sha в хранилище"
    if status == 422:
        return "GitHub отклонил запрос: " + (detail or "некорректные данные")
    return "ошибка GitHub" + (f": {detail}" if detail else f" (код {status})")


def _raise(status: int, payload: bytes) -> None:
    raise StorageError(502 if status >= 500 else status, _explain(status, payload))


# ============================================================
# ОПЕРАЦИИ
# ============================================================
def upload(path: str, content: bytes, message: str | None = None,
           sha256_expected: str | None = None) -> dict:
    """Кладёт файл в хранилище. Возвращает {path, size, sha, sha256}."""
    validate_path(path)
    _check_access()

    actual_sha256 = hashlib.sha256(content).hexdigest()
    if sha256_expected and sha256_expected.lower() != actual_sha256:
        raise StorageError(400, "sha256 не совпал с содержимым")

    if len(content) > max_bytes():
        raise StorageError(
            413,
            f"файл больше допустимого размера {max_bytes()} байт",
        )

    url = _contents_url(path)
    message = message or f"put {path}"

    for attempt in (1, 2):
        current_sha = _current_sha(url)

        body = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": branch(),
        }
        if current_sha:
            body["sha"] = current_sha

        status, payload, _ = _request("PUT", url, body=body)

        if status in (200, 201):
            data = json.loads(payload.decode("utf-8", "replace"))
            item = data.get("content") or {}
            return {
                "path": path,
                "size": int(item.get("size") or len(content)),
                "sha": item.get("sha"),
                "sha256": actual_sha256,
            }

        if status == 409 and attempt == 1:
            # Конфликт sha: перечитываем и повторяем один раз.
            time.sleep(0.3)
            continue

        if status == 404:
            raise StorageError(502, "репозиторий хранилища не найден")
        _raise(status, payload)

    raise StorageError(502, "не удалось записать файл")


def _current_sha(url: str) -> str | None:
    """sha существующего файла или None, если файла нет."""
    status, payload, _ = _request("GET", url)
    if status == 404:
        return None
    if status != 200:
        _raise(status, payload)
    try:
        data = json.loads(payload.decode("utf-8", "replace"))
        return data.get("sha")
    except ValueError:
        return None


def download(path: str) -> dict:
    """Скачивает файл. Возвращает {path, content, size, sha, sha256}."""
    validate_path(path)
    _check_access()

    url = _contents_url(path)

    # Сначала метаданные: raw-запрос не отдаёт git blob sha.
    status, meta_payload, _ = _request("GET", url)
    if status == 404:
        raise StorageError(404, "not found")
    if status != 200:
        _raise(status, meta_payload)

    blob_sha = None
    try:
        meta = json.loads(meta_payload.decode("utf-8", "replace"))
        if isinstance(meta, dict):
            blob_sha = meta.get("sha")
    except ValueError:
        pass

    # Сырые байты: принимаем identity, чтобы не ловить сжатие.
    status, payload, headers = _request(
        "GET", url, raw=True,
        accept="application/vnd.github.raw",
    )

    if status == 404:
        raise StorageError(404, "not found")
    if status != 200:
        _raise(status, payload)

    if len(payload) > max_bytes():
        raise StorageError(413, f"файл больше допустимого размера {max_bytes()} байт")

    return {
        "path": path,
        "content": payload,
        "size": len(payload),
        "sha": blob_sha,
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def metadata(path: str) -> dict:
    """Метаданные файла: size, sha, sha256."""
    validate_path(path)
    _check_access()

    url = _contents_url(path)
    status, payload, _ = _request("GET", url)

    if status == 404:
        raise StorageError(404, "not found")
    if status != 200:
        _raise(status, payload)

    data = json.loads(payload.decode("utf-8", "replace"))
    # sha256 можно вычислить скачиванием: Content API не отдаёт sha256.
    downloaded = download(path)

    return {
        "path": path,
        "size": int(data.get("size") or downloaded["size"]),
        "sha": data.get("sha"),
        "sha256": downloaded["sha256"],
    }


def delete(path: str) -> dict:
    """Удаляет файл."""
    validate_path(path)
    _check_access()

    url = _contents_url(path)
    current = _current_sha(url)
    if not current:
        raise StorageError(404, "not found")

    body = {"message": f"delete {path}", "sha": current, "branch": branch()}
    status, payload, _ = _request("DELETE", url, body=body)

    if status == 404:
        raise StorageError(404, "not found")
    if status not in (200, 204):
        _raise(status, payload)

    return {"path": path, "deleted": True}


def list_files(prefix: str | None = None) -> list[dict]:
    """Список файлов под префиксом: [{path, size, sha}]."""
    _check_access()

    prefix = (prefix or "").strip()
    if prefix:
        # Префикс — тот же путь, но можем проверять только безопасность.
        prefix = prefix.lstrip("/")
        if ".." in prefix.split("/"):
            raise StorageError(400, "prefix не должен содержать ..")

    url = _contents_url(prefix) if prefix else f"{API}/repos/{repo_slug()}/contents/"
    status, payload, _ = _request("GET", url)

    if status == 404:
        return []
    if status != 200:
        _raise(status, payload)

    try:
        data = json.loads(payload.decode("utf-8", "replace"))
    except ValueError:
        return []

    items = data if isinstance(data, list) else []

    files = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "dir":
            # Рекурсивно собираем вложенные файлы.
            files.extend(list_files(item.get("path") or ""))
            continue
        files.append({
            "path": item.get("path"),
            "size": int(item.get("size") or 0),
            "sha": item.get("sha"),
        })
    return files


def health() -> dict:
    """Проверка живости: не ходим в сеть, только проверяем конфиг."""
    repo = ""
    error = None
    try:
        repo = repo_slug()
    except StorageError as e:
        error = e.message

    if not github_token():
        error = error or "STORAGE_GITHUB_TOKEN не задан"

    return {
        "status": "ok" if not error else "error",
        "backend": "github",
        "repo": repo,
        "token_set": bool(github_token()),
        **({"error": error} if error else {}),
    }
