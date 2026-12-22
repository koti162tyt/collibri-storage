# collibri-storage — внешнее хранилище для Collibri

Модуль Collibri: складывает файлы (архивы бэкапов, настройки) в приватный
репозиторий GitHub и отдаёт их обратно. Нужен на free Render, где диск
эфемерный: `database.db`, `modules/rsn/rsn.db`, `ranks.db`,
`modules/karma_sistem/data.json` теряются при деплое.

Зависимостей нет — только стандартная библиотека (`urllib`, `json`,
`base64`, `hashlib`).

## API

Слушает `PANEL_MODULE_PORT` на `127.0.0.1`; вызывается через
`link.call('collibri-storage', ...)` или прокси `/m/collibri-storage/...`.

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/health` | `{"status":"ok","backend":"github","repo":"..."}` |
| GET | `/stats` | счётчики: uploaded, downloaded, errors, last_error |
| GET | `/list?prefix=ozernik/` | список файлов под префиксом |
| POST | `/upload` | `{path, content_b64, sha256?, message?}` → `{path, size, sha, sha256}` |
| GET | `/download?path=...` | `{ok, path, content_b64, size, sha256, sha}` |
| GET | `/metadata?path=...` | `{ok, path, size, sha, sha256}` |
| DELETE | `/delete?path=...` | `{ok, deleted, path}` |

Ошибки — `{"error": "..."}` с кодом: 400 (путь/данные), 404 (нет файла),
413 (слишком большой), 502/504 (GitHub недоступен).

```python
from link import Link

link = Link()

# выгрузить архив
link.call("collibri-storage", "/upload", method="POST", body={
    "path": "ozernik/backups/backup_2026-12-19_15-00-00.zip",
    "content_b64": base64.b64encode(archive_bytes).decode(),
    "sha256": hashlib.sha256(archive_bytes).hexdigest(),
    "message": "backup ozernik",
}, timeout=120)

# забрать
answer = link.call("collibri-storage", "/download?path=ozernik/backups/...", timeout=120)
data = base64.b64decode(answer.json()["content_b64"])
```

## Хелпер для соседних модулей

В репозитории лежит `storage_client.py` (только стандартная библиотека) —
как `transport_client.py` у транспортов. Скопируй его рядом с `link.py`:

```python
from link import Link
from storage_client import StorageClient, StorageClientError

storage = StorageClient(Link(), prefix="ozernik")

storage.upload("backups/backup.zip", data, message="backup ozernik")
data = storage.download("backups/backup.zip")
for item in storage.files("backups/"):
    print(item["path"], item["size"])
storage.delete("backups/backup.zip")
```

`prefix` — необязательный префикс модуля: все пути идут относительно него,
так два модуля не перемешают свои файлы. Без префикса работают полные пути.
Ошибки — `StorageClientError` с понятным текстом.

### Архивы: `storage_backup.py`

Второй файл рядом — переиспользуемый слой для бэкапов: выгрузка с
ротацией и безопасное восстановление. Скопируй его в модуль вместе с
`storage_client.py`:

```python
from link import Link
from storage_backup import BackupStore

store = BackupStore(Link(), prefix="ozernik", folder="backups", keep=7)

store.upload("backup_2026-12-19_15-00-00.zip", archive_bytes)
latest = store.latest()                    # {"path", "size", "sha"}
name, data = store.download_latest()       # (имя архива, байты)

# распаковать безопасно: только ожидаемые файлы, в корень модуля
store.extract(data, root_dir, allowed=["database.db", "modules/rsn/rsn.db"])
```

| Вызов | Что делает |
|---|---|
| `upload(name, data)` | кладёт архив и удаляет лишние сверх `keep` |
| `list()` / `latest()` | архивы под папкой модуля, от старых к новым |
| `download(name)` / `download_latest()` | скачивает и проверяет `sha256` |
| `extract(data, root, allowed=...)` | распаковывает безопасно: пути без `..` и абсолютных, только файлы из `allowed` |
| `prune()` | удаляет старые архивы, возвращает их пути |

Восстановление не запускает само ничего: модуль решает, когда его звать
(например, при старте до открытия базы) — так же, как Озерник.

## Настройка

1. Приватный репозиторий данных `koti162tyt/collibri-storage-data`
   (создан, ветка `main`).
2. Fine-grained PAT с правами `Contents: Read and write` только на этот
   репозиторий — положить в окружение Collibri как `STORAGE_GITHUB_TOKEN`.
3. В `conf.yaml` ядра:

```yaml
modules:
  - repo: https://github.com/koti162tyt/collibri-storage
```

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `STORAGE_GITHUB_TOKEN` | — (обязательна) | PAT с правом Contents: Read and write |
| `STORAGE_REPO` | `koti162tyt/collibri-storage-data` | owner/repo для данных |
| `STORAGE_BRANCH` | `main` | ветка репозитория данных |
| `STORAGE_MAX_BYTES` | `10485760` | максимальный размер файла |

## Безопасность

- Токен не логируется и не печатается в ошибках.
- Данные лежат только в приватном репозитории, не в публичном
  репозитории модуля.
- Путь проверяется: только `[A-Za-z0-9._/-]`, без `..`, без ведущего `/`,
  без `//`.
- Файл больше `STORAGE_MAX_BYTES` отклоняется с 413 без загрузки в GitHub.

## Проверка

```bash
python bot.py --once     # штатный выход с кодом 0
```

## Ограничения

- `metadata` делает лишний download ради `sha256`: GitHub Content API не
  отдаёт sha256, а хранить sidecar-манифест ТЗ не требует.
- `list_files` рекурсивно обходит вложенные каталоги.
- Модуль ничего не знает про структуру баз: он хранит и отдаёт файлы по
  пути. Что и когда восстанавливать — решает Озерник.
