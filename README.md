# Open Board

Open Board — открытый Kanban-трекер задач для малого бизнеса (open-source Trello clone). Серверный рендеринг на FastAPI + Jinja2, интерактив через HTMX, Alpine.js и SortableJS.

**Текущая версия:** 0.1.0 (фазы 0–11 реализованы в базовом объёме).

Реализовано сейчас:

- вход по email/паролю, роли `admin` / `member`;
- доски с участниками, колонками, карточками и drag-and-drop;
- метки, комментарии, вложения, голосование, чек-листы;
- глобальный поиск, фильтры на доске и календарный вид;
- уведомления, подписки на доски/карточки и badge в topbar;
- лента активности и статистика с Chart.js;
- dashboard со статистикой и мини-лентой активности;
- управление пользователями (admin), профиль, архив с восстановлением;
- экспорт доски (JSON/CSV), импорт JSON, шаблоны досок;
- card aging, toast-уведомления, мобильный drawer;
- SQLite по умолчанию, опционально PostgreSQL;
- демо-данные через CLI, 73+ автотеста.

За рамками текущей версии: кастомные поля на досках, полное заполнение audit log во всех CRUD-действиях, шаблоны карточек, удаление из архива.

## Содержание

- [Архитектура](#архитектура)
- [Структура проекта](#структура-проекта)
- [Быстрый старт для разработчика](#быстрый-старт-для-разработчика)
- [Конфигурация](#конфигурация)
- [База данных](#база-данных)
- [Схема данных](#схема-данных)
- [Безопасность и доступ к доскам](#безопасность-и-доступ-к-доскам)
- [Веб-слой (FastAPI)](#веб-слой-fastapi)
- [Файлы и вложения](#файлы-и-вложения)
- [CLI](#cli)
- [Тестирование](#тестирование)
- [Стиль кода](#стиль-кода)
- [Roadmap](#roadmap)
- [Лицензия](#лицензия)

## Архитектура

Приложение — монолит с фабрикой FastAPI. Вся бизнес-логика и маршруты сосредоточены в `openboard/web/app.py`. Схема БД описана декларативно в `openboard/core/schema.py` и создаётся через `metadata.create_all`.

```
+---------------------------+
|  openboard/core/schema.py |
|  SQLAlchemy MetaData      |
+-------------+-------------+
              |
              v
+-------------+-------------+      +-----------------------+
|  openboard/db.py          |      |  openboard/config.py  |
|  engine + transaction     |      |  Settings (env)       |
+-------------+-------------+      +-----------------------+
              |
              v
+-------------+-------------+      +-----------------------+
|  openboard/core/security  |      |  openboard/bootstrap  |
|  bcrypt, board access    |      |  init_engine          |
+-------------+-------------+      +-----------------------+
              |
              v
+-------------+-------------+
|  openboard/web/app.py     |
|  FastAPI + все маршруты   |
+-------------+-------------+
              |
              v
+-------------+-------------+
|  Jinja2 templates         |
|  HTMX / Alpine / Sortable |
+---------------------------+
```

Ключевые решения:

- **Без SPA** — страницы рендерятся на сервере; drag-and-drop карточек и колонок отправляет JSON через `fetch`.
- **Tailwind CDN** — без шага сборки фронтенда.
- **Сессии** — `Starlette.SessionMiddleware` + `user_id` в cookie.
- **Мульти-доска** — у каждой доски свои колонки, метки и карточки; доступ через `sys_board_members`.
- **Файлы на диске** — вложения в `uploads/{board_slug}/{card_id}/`.

## Структура проекта

```
open-board/
├── pyproject.toml
├── README.md
├── user-manual.md
├── open-board-plan.md
├── LICENSE
├── data/                         # SQLite, .secret_key
├── uploads/                      # вложения к карточкам
├── src/openboard/
│   ├── cli.py                    # Typer: init-db, seed-demo, run, set-password
│   ├── config.py                 # OPENBOARD_* env
│   ├── db.py                     # engine + transaction()
│   ├── bootstrap.py              # init_engine()
│   ├── core/
│   │   ├── context.py            # RequestContext
│   │   ├── schema.py             # все таблицы SQLAlchemy
│   │   ├── security.py           # auth, require_board_access
│   │   ├── audit.py              # заготовки аудита
│   │   └── naming.py             # unique_slug()
│   └── web/
│       ├── app.py                # create_app(), все маршруты
│       └── templates/
│           ├── base.html
│           ├── login.html
│           ├── dashboard.html
│           ├── board_view.html
│           ├── board_form.html
│           ├── card_modal.html
│           ├── activity.html
│           ├── archive.html
│           ├── users.html
│           ├── profile.html
│           ├── templates.html
│           ├── error.html
│           └── partials/sidebar_panel.html
└── tests/                        # pytest (73+ tests)
```

Системные таблицы имеют префикс `sys_`. Прикладные — без префикса (`columns`, `cards`, `labels`, …).

## Быстрый старт для разработчика

Требования: Python 3.11+.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\openboard init-db
.\.venv\Scripts\openboard seed-demo
.\.venv\Scripts\openboard run --port 8001
```

Откройте http://127.0.0.1:8001 и войдите как `admin@example.local` / `admin`.

Второй демо-пользователь: `manager@example.local` / `manager`.

Запуск с автоперезагрузкой:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\uvicorn openboard.web.app:create_app --factory --reload --port 8001
```

> Шаблоны Jinja2 ищутся по пути `src/openboard/web/templates` относительно рабочей директории. Запускайте сервер из корня репозитория.

## Конфигурация

Настройки — `openboard/config.py:Settings`:

| Переменная               | Назначение                         | По умолчанию                    |
|--------------------------|------------------------------------|---------------------------------|
| `OPENBOARD_DATABASE_URL` | URL БД (SQLAlchemy)                | `sqlite:///data/open_board.db`  |
| `OPENBOARD_SECRET_KEY`   | Ключ подписи cookie-сессий         | авто в `data/.secret_key`       |
| `OPENBOARD_UPLOAD_DIR`   | Каталог для вложений               | `uploads`                       |

`data/.secret_key` создаётся при первом запуске (48 байт, `secrets.token_urlsafe`). Удаление файла инвалидирует все сессии.

Максимальный размер загрузки: **10 MB** (`Settings.max_upload_size`).

## База данных

`openboard/db.py`:

- `create_db_engine(url)` — `sqlalchemy.create_engine(..., future=True)`;
- для SQLite: PRAGMA `journal_mode=WAL`, `busy_timeout=5000`, `foreign_keys=ON`;
- `transaction(engine)` — контекстный менеджер `engine.begin()`.

Для PostgreSQL: `pip install -e ".[postgres]"` и `OPENBOARD_DATABASE_URL=postgresql+psycopg://user:pass@host/db`.

Инициализация:

```powershell
openboard init-db    # create_all из schema.py
```

Метаданные сохраняются на движке: `engine._openboard_metadata` — используется в маршрутах через `_table(conn, name)`.

## Схема данных

Определение — `openboard/core/schema.py`.

### Системные таблицы

| Таблица              | Назначение                                      |
|----------------------|-------------------------------------------------|
| `sys_users`          | Пользователи (email, bcrypt hash, role)         |
| `sys_boards`         | Доски (slug, фон, archived, voting_enabled)    |
| `sys_board_members`  | Участники доски (owner / editor / viewer)       |
| `sys_audit_log`      | Аудит изменений (before/after JSON)             |
| `sys_operation_log`  | Краткий журнал операций                         |
| `sys_board_templates`| Шаблоны досок (JSON, для фазы 11)               |

### Прикладные таблицы

| Таблица            | Назначение                                |
|--------------------|-------------------------------------------|
| `columns`          | Колонки Kanban (position, color, wip_limit) |
| `cards`            | Карточки (priority 0–4, due_date, assignee) |
| `labels`           | Метки доски                               |
| `card_labels`      | M2M карточка ↔ метка                      |
| `comments`         | Комментарии к карточке                    |
| `attachments`      | Вложения (путь на диске)                  |
| `card_votes`       | Голоса за карточку                        |
| `checklists`       | Чек-листы на карточке                     |
| `checklist_items`  | Пункты чек-листа                          |
| `notifications`    | Уведомления (схема готова, UI — фаза 7)   |
| `card_watchers`    | Подписки на карточку                      |
| `board_watchers`   | Подписки на доску                         |
| `custom_fields`    | Кастомные поля (фаза 9)                   |
| `custom_field_values` | Значения кастомных полей               |

Приоритет карточки: `0` = нет, `1` = low, `2` = medium, `3` = high, `4` = urgent.

## Безопасность и доступ к доскам

`openboard/core/security.py`:

- `hash_password` / `verify_password` — bcrypt;
- `authenticate(connection, email, password)` — возвращает dict пользователя;
- `load_user_context(connection, user_id)` → `RequestContext`;
- `require_board_access(connection, context, board_id, min_role)` — иерархия `viewer < editor < owner`; admin проходит всегда.

Роли на уровне системы:

- `admin` — полный доступ, страница `/users`;
- `member` — обычный пользователь.

Сессия: `request.session["user_id"]`. Неавторизованные запросы к защищённым маршрутам → редирект на `/login?next=...`.

## Веб-слой (FastAPI)

`openboard/web/app.py:create_app()`:

- `SessionMiddleware(secret_key=settings.secret_key, same_site="lax")`;
- `Jinja2Templates(directory="src/openboard/web/templates")`;
- фильтр шаблона `tojson` для безопасной сериализации в JS;
- `AuthenticationError` → редирект на login;
- `PermissionDenied` → `error.html` (403).

Зависимость `CurrentContext = Annotated[RequestContext, Depends(current_context)]` — на всех защищённых эндпоинтах.

### Маршруты (реализованные)

| Метод    | Путь                                              | Назначение                          |
|----------|---------------------------------------------------|-------------------------------------|
| GET      | `/login`                                          | Форма входа                         |
| POST     | `/login`, `/logout`                               | Вход / выход                        |
| GET      | `/`                                               | Dashboard                           |
| GET/POST | `/boards/new`                                     | Создание доски                      |
| GET      | `/boards/{slug}`                                  | Kanban-доска                        |
| GET/POST | `/boards/{slug}/edit`                             | Редактирование доски                |
| POST     | `/boards/{slug}/archive`, `.../delete`              | Архив / удаление доски              |
| POST     | `/boards/{slug}/columns`                          | Создать колонку                     |
| POST     | `/boards/{slug}/columns/{id}/edit`, `.../delete`  | Колонка                             |
| POST     | `/boards/{slug}/columns/reorder`                  | JSON: порядок колонок (SortableJS)  |
| POST     | `/boards/{slug}/columns/{col_id}/cards`           | Создать карточку                    |
| GET      | `/boards/{slug}/cards/{id}`                       | Страница карточки (детали)          |
| POST     | `/boards/{slug}/cards/{id}/edit`                  | Title / description                 |
| POST     | `/boards/{slug}/cards/{id}/move`                  | JSON: column_id, position (DnD)     |
| POST     | `/boards/{slug}/cards/{id}/assign`                | Исполнитель                         |
| POST     | `/boards/{slug}/cards/{id}/priority`              | Приоритет                           |
| POST     | `/boards/{slug}/cards/{id}/due`                   | Срок (YYYY-MM-DD)                   |
| POST     | `/boards/{slug}/cards/{id}/complete`              | Toggle выполнено                    |
| POST     | `/boards/{slug}/cards/{id}/archive`, `.../delete` | Архив / удаление карточки           |
| POST     | `/boards/{slug}/labels`                           | Создать метку                       |
| POST     | `/boards/{slug}/cards/{id}/labels`                | Назначить метки (checkboxes)        |
| POST     | `/boards/{slug}/cards/{id}/comments`              | Комментарий                         |
| POST     | `/boards/{slug}/comments/{id}/delete`             | Удалить комментарий                 |
| POST     | `/boards/{slug}/cards/{id}/attachments`           | Загрузка файла (multipart)          |
| GET      | `/boards/{slug}/attachments/{id}`                 | Скачать / показать вложение         |
| POST     | `/boards/{slug}/attachments/{id}/delete`          | Удалить вложение                    |
| POST     | `.../attachments/{id}/cover`, `.../remove-cover`  | Обложка карточки                    |
| POST     | `/boards/{slug}/cards/{id}/vote`, `.../unvote`    | Голосование                         |
| POST     | `/boards/{slug}/cards/{id}/checklists`            | Создать чек-лист                    |
| POST     | `/boards/{slug}/checklists/{id}/delete`           | Удалить чек-лист                    |
| POST     | `/boards/{slug}/checklists/{id}/items`            | Добавить пункт                      |
| POST     | `/boards/{slug}/checklists/items/{id}/toggle`     | Отметить пункт                      |
| POST     | `/boards/{slug}/checklists/items/{id}/delete`     | Удалить пункт                       |
| GET      | `/activity`                                       | Лента активности (audit log)        |
| GET      | `/archive`                                        | Просмотр архива                     |
| GET      | `/users`                                          | Список пользователей (admin)        |
| GET      | `/search`, `/stats`, `/profile`                   | Поиск, статистика, профиль          |
| GET      | `/templates`                                      | Шаблоны досок                       |
| POST     | `/boards/import`, `/boards/from-template/{id}`    | Импорт / создание из шаблона        |
| GET      | `/boards/{slug}/export?format=json\|csv`          | Экспорт доски                       |
| POST     | `/boards/{slug}/save-template`                    | Сохранить доску как шаблон          |

### Шаблоны

- `base.html` — сайдбар + main; флаг `full_width` для Kanban на всю ширину;
- `board_view.html` — SortableJS для карточек и колонок, Alpine.js для inline-форм;
- `card_modal.html` — полноэкранная страница деталей карточки (не HTMX-modal);
- `stub.html` — placeholder для ещё не реализованных разделов.

### Drag-and-drop

В `board_view.html` при `onEnd` SortableJS:

```javascript
await fetch(`/boards/${slug}/cards/${cardId}/move`, {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({column_id, position}),
});
```

Порядок колонок — `POST /boards/{slug}/columns/reorder` с `{order: [id, ...]}`.

## Файлы и вложения

Путь сохранения: `uploads/{board_slug}/{card_id}/{uuid}_{filename}`.

Ограничения: 10 MB; `mime_type` сохраняется; `is_image` выставляется для `image/*`.

Обложка карточки: `cards.cover_attachment_id` → `GET /boards/{slug}/attachments/{id}`.

## CLI

`openboard/cli.py` — Typer. Точка входа: `openboard = "openboard.cli:app"`.

| Команда                              | Описание                                      |
|--------------------------------------|-----------------------------------------------|
| `init-db`                            | Создать таблицы                               |
| `seed-demo`                          | Демо: 2 пользователя, 1 доска, 10 карточек   |
| `run [--host 127.0.0.1] [--port 8001]` | Запуск uvicorn                              |
| `set-password <email> <password>`      | Сменить пароль пользователя                   |

`seed-demo` идемпотентен: не дублирует пользователей и доску, если они уже есть.

## Тестирование

Зависимости dev: `httpx`, `pytest`, `ruff`.

```powershell
.\.venv\Scripts\pytest -q
.\.venv\Scripts\ruff check .
```

Тесты: `tests/test_*.py` — auth, boards, cards, search, notifications, stats, archive, users, profile, export.

```powershell
.\.venv\Scripts\pytest -q
.\.venv\Scripts\ruff check .
```

Пример ручной проверки через TestClient:

```powershell
$env:PYTHONPATH = "src"
python -c "from fastapi.testclient import TestClient; from openboard.web.app import create_app; c = TestClient(create_app()); print(c.get('/login').status_code)"
```

## Стиль кода

`ruff` (`pyproject.toml`): правила `E, F, I, UP, B`, `line-length = 100`, `target-version = "py311"`.

Соглашения:

- `from __future__ import annotations` в каждом модуле;
- UTC-время через `openboard.core.schema.utcnow()` (naive datetime);
- доступ к таблицам в маршрутах — `_table(conn, "name")`;
- ошибки домена: `AuthenticationError`, `PermissionDenied`.

## Roadmap

Полный план — `open-board-plan.md`. Статус по фазам:

| Фаза | Тема                              | Статус        |
|------|-----------------------------------|---------------|
| 0    | Scaffold                          | ✅ Готово      |
| 1    | Auth и пользователи               | ✅ Готово      |
| 2    | Доски                             | ✅ Основное    |
| 3    | Колонки + WIP                     | ✅ Основное    |
| 4    | Карточки + DnD                    | ✅ Основное    |
| 5    | Метки, комментарии, вложения, голоса | ✅ Основное |
| 5.5  | Чек-листы                         | ✅ Основное    |
| 6    | Поиск, фильтры, календарь         | ✅ Основное    |
| 7    | Уведомления и watch               | ✅ Основное    |
| 8    | Активность и статистика           | ✅ Базово      |
| 9    | User mgmt, архив, custom fields   | ✅ Основное (без custom fields) |
| 10   | UX-полировка                      | ✅ Основное    |
| 11   | README, тесты, экспорт, шаблоны   | ✅ Основное    |

Ближайшие задачи (post-1.0):

- кастомные поля на досках (схема готова);
- подключить `log_audit` ко всем create/update/delete/move действиям;
- удаление объектов из архива (не только restore);
- шаблоны карточек.

## Лицензия

AGPL-3.0-or-later. См. `LICENSE`.

Пользовательская инструкция — [`user-manual.md`](user-manual.md).
