# Open Board — План разработки (v2)

> **Kanban-трекер задач (open-source Trello clone) для малого бизнеса**
> Стек: Python 3.11+ / FastAPI / SQLAlchemy 2.0 / Jinja2 / HTMX / Alpine.js / Tailwind CSS / SortableJS / Chart.js
> Расположение: `C:\Users\slesa\open-board\`
> Лицензия: AGPL-3.0-or-later (как Open ERP)

---

## ФАЗА 0: Scaffold и инфраструктура

### 0.1 Структура проекта
```
open-board/
├── pyproject.toml
├── README.md
├── LICENSE
├── .gitignore
├── data/                         # SQLite DB, secret key
├── uploads/                      # Прикреплённые файлы
├── src/openboard/
│   ├── __init__.py
│   ├── cli.py                    # Typer CLI (init-db, seed-demo, run, set-password)
│   ├── config.py                 # Settings (database_url, secret_key, upload_dir)
│   ├── db.py                     # Engine + transaction context manager
│   ├── bootstrap.py              # init_engine, create_all, seed admin user
│   ├── core/
│   │   ├── __init__.py
│   │   ├── context.py            # RequestContext (user_id, org_id, is_admin, name, email)
│   │   ├── schema.py             # SQLAlchemy table definitions (ALL tables)
│   │   ├── security.py           # bcrypt auth, permissions, session
│   │   ├── audit.py              # Activity log + operation log helpers
│   │   └── search.py             # Глобальный поиск по БД
│   └── web/
│       ├── __init__.py
│       ├── app.py                # FastAPI app factory, ALL routes
│       └── templates/
│           ├── base.html         # Layout: sidebar + main + topbar (как Open ERP)
│           ├── login.html
│           ├── dashboard.html    # Главная: список досок + статистика
│           ├── board_view.html   # Канбан-доска с колонками и карточками
│           ├── board_calendar.html # Календарный вид доски
│           ├── board_form.html   # Создание/редактирование доски
│           ├── card_modal.html   # Модальное окно с деталями карточки
│           ├── card_edit.html    # Редактирование карточки (inline form)
│           ├── label_form.html   # Создание/редактирование метки
│           ├── checklist_form.html # Форма чек-листа
│           ├── search.html       # Результаты глобального поиска
│           ├── activity.html     # Лента активности (global + per-board)
│           ├── notifications.html # Выпадающая панель уведомлений
│           ├── archive.html      # Архив: доски, колонки, карточки
│           ├── stats.html        # Статистика пользователей
│           ├── users.html        # Управление пользователями (admin)
│           ├── profile.html      # Свой профиль
│           ├── templates_mgmt.html # Управление шаблонами досок/карточек
│           ├── export.html       # Экспорт доски
│           ├── partials/
│           │   ├── sidebar_panel.html   # Навигация (как Open ERP)
│           │   ├── topbar.html          # Шапка: поиск, уведомления, аватар
│           │   ├── card.html            # Карточка в колонке
│           │   ├── column.html          # Колонка на доске
│           │   ├── avatar.html          # Аватарка пользователя
│           │   ├── notification_item.html # Элемент уведомления
│           │   └── checklist.html       # Чек-лист внутри карточки
│           └── error.html
├── tests/
│   ├── conftest.py
│   ├── test_auth.py
│   ├── test_boards.py
│   ├── test_cards.py
│   ├── test_checklists.py
│   ├── test_labels.py
│   ├── test_attachments.py
│   ├── test_comments.py
│   ├── test_search.py
│   ├── test_notifications.py
│   ├── test_stats.py
│   └── test_archive.py
└── docs/
    ├── developer.md
    └── screenshots/
```

### 0.2 pyproject.toml
- dependencies: bcrypt, fastapi, itsdangerous, jinja2, python-multipart, sqlalchemy, typer, uvicorn, aiofiles
- dev: httpx, pytest, ruff
- entry point: `openboard = "openboard.cli:app"`

### 0.3 config.py
- DB_URL env: `OPENBOARD_DATABASE_URL` (default: `sqlite:///data/open_board.db`)
- SECRET_KEY env: `OPENBOARD_SECRET_KEY` (auto-gen в data/.secret_key)
- UPLOAD_DIR: `uploads/`
- MAX_UPLOAD_SIZE: 10 MB

### 0.4 db.py
- create_db_engine() — SQLite pragmas (WAL, busy_timeout, foreign_keys)
- transaction(engine) — context manager

### 0.5 cli.py
- `init-db` — создать таблицы
- `seed-demo` — тестовые данные (admin@example.local / admin)
- `set-password <email> <password>`
- `run --host --port` — uvicorn

### 0.6 bootstrap.py
- init_engine() → (engine, metadata)
- Создаёт все таблицы через schema.create_all
- Сидит admin user при первом запуске

**✅ Критерий готовности:** `openboard init-db && openboard seed-demo && openboard run` → пустой сервер с login страницей

---

## ФАЗА 1: Auth и пользователи

### 1.1 Schema — системные таблицы (schema.py)
```
sys_users
  id, email (unique), name, password_hash, avatar_color, bio (text, nullable),
  is_active, role (admin/member), created_at

sys_boards
  id, name, slug, description, position (int), background_color (hex, nullable),
  background_image (path, nullable),
  archived (bool), archived_at (datetime, nullable),
  created_by, created_at, updated_at

sys_board_members
  board_id (FK), user_id (FK), role (owner/editor/viewer), joined_at
  PK: (board_id, user_id)

sys_audit_log
  id, occurred_at, user_id, board_id (nullable), object_type, object_id,
  operation, before_json, after_json

sys_operation_log
  id, occurred_at, user_id, operation, object_type, object_id, details
```

### 1.2 security.py
- hash_password(password) → bcrypt
- verify_password(password, hash) → bool
- authenticate(connection, email, password) → user dict
- load_user_context(connection, user_id) → RequestContext
- require_board_access(connection, context, board_id, min_role) — проверка членства

### 1.3 Routes
- `GET /login` — форма входа
- `POST /login` — аутентификация
- `POST /logout` — выход

**✅ Критерий готовности:** Можно войти как admin@example.local / admin, увидеть пустой dashboard

---

## ФАЗА 2: Доски (Boards)

### 2.1 Routes
- `GET /` — dashboard: список досок пользователя + быстрая статистика
- `GET /boards/new` — форма создания
- `POST /boards/new` — создать доску (slug from name, owner = current user)
- `GET /boards/{slug}` — канбан-доска
- `GET /boards/{slug}/calendar` — календарный вид (см. Фазу 6.3)
- `GET /boards/{slug}/edit` — форма редактирования (имя, описание, фон)
- `POST /boards/{slug}/edit` — обновить
- `POST /boards/{slug}/archive` — архивировать
- `POST /boards/{slug}/delete` — удалить
- `GET /boards/{slug}/members` — управление участниками
- `POST /boards/{slug}/members/add` — добавить участника
- `POST /boards/{slug}/members/{user_id}/remove` — удалить участника
- `POST /boards/{slug}/members/{user_id}/role` — изменить роль
- `GET /boards/{slug}/export` — экспорт доски (JSON/CSV) (см. Фазу 10)

### 2.2 Dashboard (`/`)
- Карточки досок (grid), каждая с количеством колонок, карточек, участников
- Кнопка "Создать доску"
- Раздел "Архив" (архивированные доски)
- Активность за последние 24ч (мини-лента)
- Быстрая статистика: мои карточки в работе, просроченные, завершённые за неделю

### 2.3 Фон доски
- Выбор цвета из палитры (8预设 цветов) или загрузка изображения
- Применяется как background на странице доски

**✅ Критерий готовности:** Можно создать доску, перейти в неё, увидеть пустую страницу с placeholder "Создайте первую колонку"

---

## ФАЗА 3: Колонки (Columns)

### 3.1 Schema
```
columns
  id, board_id (FK), name, position (int), color (hex, default #6B7280),
  wip_limit (int, nullable), archived (bool), archived_at (datetime, nullable),
  created_at, updated_at
  Index: (board_id, position)
```

### 3.2 Routes
- `POST /boards/{slug}/columns` — создать колонку (HTMX fragment)
- `POST /boards/{slug}/columns/{col_id}/edit` — переименовать / изменить цвет / WIP-лимит
- `POST /boards/{slug}/columns/{col_id}/delete` — удалить
- `POST /boards/{slug}/columns/{col_id}/archive` — архивировать (с восстановлением)
- `POST /boards/{slug}/columns/{col_id}/move` — изменить позицию (drag-drop)
- `POST /boards/{slug}/columns/reorder` — массовое обновление позиций

### 3.3 UI на доске
- Горизонтальный скролл колонок
- Кнопка "+ Добавить колонку" в конце
- Каждая колонка: header (имя, цветная полоска, кол-во карточек / WIP-лимит), список карточек, "+ Добавить карточку"
- Drag-and-drop колонок (SortableJS)
- **WIP-лимит:** если карточек больше лимита → колонка подсвечивается красным border + бейдж "WIP превышен"
- **Архив колонок:** архивированные не видны на доске, но доступны на странице архива

**✅ Критерий готовности:** На доске можно создавать колонки, перемещать их, переименовывать, WIP-лимиты работают

---

## ФАЗА 4: Карточки (Cards) — ядро

### 4.1 Schema
```
cards
  id, board_id (FK), column_id (FK), title, description (text), position (int in column),
  priority (int: 0=none, 1=low, 2=medium, 3=high, 4=urgent),
  due_date (date, nullable),
  due_time (time, nullable),
  reminder_sent (bool, default false),
  completed (bool, default false),
  completed_at (datetime, nullable),
  completed_by (user_id, nullable),
  assigned_to (user_id, nullable),
  cover_attachment_id (FK attachments, nullable),
  is_template (bool, default false),
  source_card_id (FK cards, nullable),  -- откуда скопировано
  archived (bool, default false),
  archived_at (datetime, nullable),
  created_by, created_at, updated_at
  Index: (column_id, position)
  Index: (board_id, assigned_to)
  Index: (board_id, due_date)
  Index: (board_id, archived)
```

### 4.2 Routes — базовые
- `POST /boards/{slug}/columns/{col_id}/cards` — создать карточку в колонке
- `GET /boards/{slug}/cards/{card_id}` — модальное окно с деталями (HTMX partial)
- `POST /boards/{slug}/cards/{card_id}/edit` — обновить title / description
- `POST /boards/{slug}/cards/{card_id}/move` — переместить в другую колонку / позицию (drag-drop)
- `POST /boards/{slug}/cards/{card_id}/assign` — назначить исполнителя
- `POST /boards/{slug}/cards/{card_id}/priority` — изменить приоритет
- `POST /boards/{slug}/cards/{card_id}/due` — установить due date
- `POST /boards/{slug}/cards/{card_id}/complete` — отметить выполненной
- `POST /boards/{slug}/cards/{card_id}/archive` — архивировать
- `POST /boards/{slug}/cards/{card_id}/delete` — удалить
- `POST /boards/{slug}/columns/{col_id}/reorder` — обновить позиции карточек при drag-drop

### 4.3 Routes — расширенные
- `POST /boards/{slug}/cards/{card_id}/copy` — скопировать карточку (на той же доске, выбор колонки)
- `POST /boards/{slug}/cards/{card_id}/move-to-board` — переместить на другую доску (выбор доски + колонки)
- `POST /boards/{slug}/cards/{card_id}/cover` — установить обложку из вложения
- `POST /boards/{slug}/cards/{card_id}/remove-cover` — убрать обложку
- `POST /boards/{slug}/cards/{card_id}/make-template` — сделать карточку шаблоном
- `POST /boards/{slug}/cards/{card_id}/vote` — проголосовать (см. Фазу 5)

### 4.4 Модальное окно карточки
- **Header:** title (editable inline), иконка приоритета, кнопка закрыть
- **Cover image** (если установлена): на всю ширину сверху
- **Left column (основное):**
  - Мета-строка: колонка, автор, создано, метки,Due date
  - Описание (textarea, markdown-lite)
  - Чек-листы (Фаза 5.5)
  - Голосование (Фаза 5)
  - Вложения (Фаза 5)
  - Комментарии (Фаза 5)
- **Right column (метаданные):**
  - Исполнитель (avatar + name dropdown)
  - Приоритет (color-coded select)
  - Due date (date picker)
  - Метки (цветные badges, управление)
  - Подписчики (watch) — список аватаров
  - Активность по карточке (мини-лента)
- **Sidebar actions:**
  - Скопировать, Переместить на другую доску, Архивировать, Удалить
  - Сделать шаблоном, Печать

### 4.5 Drag-and-drop
- SortableJS (https://cdn.jsdelivr.net/npm/sortablejs@1.15.3/Sortable.min.js)
- Колонки перетаскиваются между собой
- Карточки перетаскиваются между колонками и внутри колонки
- При drop → POST через HTMX/fetch с новыми position + column_id

### 4.6 Визуальные индикаторы на карточке в колонке
- Полоса слева по приоритету (urgent=red, high=orange, medium=yellow, low=blue, none=gray)
- Cover image (если есть) — мини-превью сверху карточки
- Иконка календаря + дата (краснеет если просрочено)
- Аватар исполнителя в углу
- Метки-бейджи
- Иконка вложений (📎) с количеством
- Иконка комментариев (💬) с количеством
- Иконка чек-листа (✅ 3/5) с прогрессом
- Иконка голосования (👍 4)
- Card aging: карточка слегка тускнеет если не обновлялась >7 дней

**✅ Критерий готовности:** Полноценный канбан: карточки создаются, перемещаются DnD, редактируются, копируются, архивируются

---

## ФАЗА 5: Метки, Комментарии, Вложения, Голосование

### 5.1 Labels — Schema
```
labels
  id, board_id (FK), name, color (hex), position (int)
  Index: (board_id)

card_labels
  card_id (FK), label_id (FK)
  PK: (card_id, label_id)
```

### 5.2 Labels — Routes
- `GET /boards/{slug}/labels` — список меток доски
- `POST /boards/{slug}/labels` — создать метку (name + color)
- `POST /boards/{slug}/labels/{label_id}/edit` — редактировать
- `POST /boards/{slug}/labels/{label_id}/delete` — удалить
- `POST /boards/{slug}/cards/{card_id}/labels` — добавить метку к карточке
- `POST /boards/{slug}/cards/{card_id}/labels/{label_id}/remove` — убрать метку

### 5.3 Labels — UI
- Предустановленные цвета: green, yellow, orange, red, purple, blue, sky, lime, pink, black
- На карточке: цветные маленькие бейджи внизу title
- В модалке карточки: панель управления метками (чекбоксы)
- На доске: фильтр по метке (клик по бейджу)

### 5.4 Comments — Schema
```
comments
  id, card_id (FK), user_id (FK), body (text), created_at, updated_at
  Index: (card_id, created_at)
```

### 5.5 Comments — Routes
- `POST /boards/{slug}/cards/{card_id}/comments` — добавить комментарий
- `POST /boards/{slug}/comments/{comment_id}/edit` — редактировать (только свой)
- `POST /boards/{slug}/comments/{comment_id}/delete` — удалить (свой или admin)
- `GET /boards/{slug}/cards/{card_id}/comments` — список (HTMX partial)

### 5.6 Comments — парсинг
- `@username` → ссылка на пользователя + уведомление (Фаза 7)
- `#card-title` → ссылка на карточку (поиск по title)
- Markdown-lite: **bold**, *italic*, `code`, ```code block```, ссылки

### 5.7 Attachments — Schema
```
attachments
  id, card_id (FK), filename, stored_filename (uuid), file_size, mime_type,
  is_image (bool), width (int, nullable), height (int, nullable),
  uploaded_by (user_id), created_at
  Index: (card_id)
```

### 5.8 Attachments — Routes
- `POST /boards/{slug}/cards/{card_id}/attachments` — загрузить файл (multipart)
- `GET /boards/{slug}/attachments/{att_id}` — скачать файл (FileResponse)
- `GET /boards/{slug}/attachments/{att_id}/preview` — превью (для изображений)
- `POST /boards/{slug}/attachments/{att_id}/delete` — удалить вложение
- `GET /boards/{slug}/cards/{card_id}/attachments` — список (HTMX partial)
- `POST /boards/{slug}/cards/{card_id}/attachments/{att_id}/cover` — сделать обложкой карточки

### 5.9 Attachments — хранение
- Файлы сохраняются в `uploads/{board_slug}/{card_id}/{uuid}_{filename}`
- Ограничения: 10 MB, проверка mime-type (images, docs, pdf, zip, текст)
- Для изображений: определение размеров при загрузке
- Cover image:attachment может быть установлен как cover карточки

### 5.10 Voting — Schema
```
card_votes
  id, card_id (FK), user_id (FK), voted_at
  Unique: (card_id, user_id)
  Index: (card_id)
```

### 5.11 Voting — Routes
- `POST /boards/{slug}/cards/{card_id}/vote` — проголосовать (toggle)
- `POST /boards/{slug}/cards/{card_id}/unvote` — снять голос
- `GET /boards/{slug}/cards/{card_id}/votes` — список проголосовавших

### 5.12 Voting — UI
- В модалке карточки: блок голосования (количество + кнопка "Голосовать"/"Снять голос")
- На карточке в колонке: иконка 👍 с количеством (если есть голоса)
- Включается/выключается в настройках доски

**✅ Критерий готовности:** Карточки обрастают метками, комментариями с @mentions, вложениями с cover, голосованием

---

## ФАЗА 5.5: Чек-листы (Subtasks)

### 5.5.1 Schema
```
checklists
  id, card_id (FK), title, position (int), created_at
  Index: (card_id, position)

checklist_items
  id, checklist_id (FK), text, checked (bool), position (int),
  assigned_to (user_id, nullable), completed_at (datetime, nullable),
  created_at
  Index: (checklist_id, position)
```

### 5.5.2 Routes
- `POST /boards/{slug}/cards/{card_id}/checklists` — создать чек-лист
- `POST /boards/{slug}/checklists/{cl_id}/edit` — переименовать
- `POST /boards/{slug}/checklists/{cl_id}/delete` — удалить
- `POST /boards/{slug}/checklists/{cl_id}/items` — добавить пункт
- `POST /boards/{slug}/checklists/items/{item_id}/toggle` — отметить/снять галку
- `POST /boards/{slug}/checklists/items/{item_id}/edit` — переименовать пункт
- `POST /boards/{slug}/checklists/items/{item_id}/assign` — назначить исполнителя
- `POST /boards/{slug}/checklists/items/{item_id}/delete` — удалить пункт
- `POST /boards/{slug}/checklists/{cl_id}/reorder` — изменить порядок пунктов

### 5.5.3 UI в модалке карточки
- Каждый чек-лист: заголовок, прогресс-бар (X/Y completed), кнопка удалить
- Пункты: чекбокс, текст, аватар исполнителя, кнопки (edit, delete)
- DnD пунктов внутри чек-листа
- Можно добавить несколько чек-листов на карточку
- На карточке в колонке: иконка ✅ 3/5 (итог по всем чек-листам)

**✅ Критерий готовности:** Чек-листы работают, прогресс отображается, пункты назначаются

---

## ФАЗА 6: Поиск, Фильтрация, Календарь

### 6.1 Глобальный поиск
- **Routes:**
  - `GET /search?q=...` — результаты поиска (full page)
  - `GET /api/search?q=...&limit=10` — для live-search dropdown в topbar
- **Ищет по:**
  - Названиям карточек (все доски, где пользователь участник)
  - Описаниям карточек
  - Комментариям
  - Названиям досок
  - Названиям чек-лист-пунктов
- **UI:**
  - Поиск в topbar (как Trello): input с live-dropdown (Alpine.js + HTMX)
  - Результаты группируются по доскам
  - Клик на результат → переход на карточку
- **Реализация:** SQL LIKE для SQLite, FTS опционально позже

### 6.2 Фильтры на доске
- По исполнителю (dropdown с аватарами)
- По метке (клик по бейджу или dropdown)
- По приоритету (dropdown)
- По due date (просроченные / сегодня / на неделе / нет даты)
- По тексту (search box на доске)
- По статусу (активные / завершённые / архивные)
- Сброс фильтров
- **Реализация:** Alpine.js store для состояния, HTMX для перерисовки

### 6.3 Календарный вид доски
- `GET /boards/{slug}/calendar?month=2026-06` — месячный календарь
- Карточки располагаются по due_date
- Карточки без due_date — в боковой панели "Без даты"
- Клик на карточку → модальное окно
- Drag карточки между днями → обновление due_date
- Переключатель Board / Calendar вверху доски

### 6.4 WIP-лимиты (логика)
- При превышении лимита: колонка подсвечивается красным, бейдж "⚠️ WIP: 6/5"
- В настройках колонки можно задать WIP-лимит
- Опционально: блокировка создания карточек при превышении (soft/hard mode)

**✅ Критерий готовности:** Глобальный поиск работает, фильтры и календарь функциональны

---

## ФАЗА 7: Уведомления и подписки

### 7.1 Notifications — Schema
```
notifications
  id, user_id (FK), type (string: mention/assignment/due_date/card_moved/comment/comment_reply/vote),
  actor_id (user_id — кто вызвал),
  board_id (FK, nullable), card_id (FK, nullable), comment_id (FK, nullable),
  read (bool, default false), read_at (datetime, nullable),
  created_at
  Index: (user_id, read, created_at)

card_watchers
  card_id (FK), user_id (FK), watched_at
  PK: (card_id, user_id)

board_watchers
  board_id (FK), user_id (FK), watched_at
  PK: (board_id, user_id)
```

### 7.2 Notifications — Routes
- `GET /notifications` — список всех уведомлений (page)
- `GET /api/notifications/unread` — JSON непрочитанных (для badge)
- `POST /notifications/{id}/read` — отметить прочитанным
- `POST /notifications/read-all` — отметить все прочитанными
- `POST /boards/{slug}/cards/{card_id}/watch` — подписаться на карточку
- `POST /boards/{slug}/cards/{card_id}/unwatch` — отписаться
- `POST /boards/{slug}/watch` — подписаться на доску
- `POST /boards/{slug}/unwatch` — отписаться от доски

### 7.3 Триггеры уведомлений
| Событие | Кому | Тип |
|---------|------|-----|
| `@mention` в комментарии | упомянутый пользователь | mention |
| Назначение на карточку | назначенный | assignment |
| Комментарий на карточке | watch-еры карточки + назначенный + автор | comment |
| Ответ на комментарий | автор исходного комментария | comment_reply |
| Карточка перемещена | watch-еры + назначенный | card_moved |
| Due date через 24ч | назначенный | due_date |
| За голосование | — (без уведомления, только визуально) | — |
| Добавление в доску | новый участник | board_invite |

### 7.4 Notifications — UI
- **Колокольчик** в topbar с бейджем непрочитанных
- Клик → dropdown с последними уведомлениями (HTMX partial)
- "Отметить все прочитанными"
- "Показать все" → страница /notifications
- Каждое уведомление: аватар actor-а, текст, время, ссылка на карточку
- Непрочитанные подсвечены
- **Email (опционально):** отправка на email при включённой настройке (SMTP config)

### 7.5 Subscribe/Watch
- Кнопка "Watch" / "Watching" на карточке и доске
- Watchers видны в модалке карточки (аватары)
- Автоматически добавляется в watch-еры при: создании карточки, комментарии, назначении
- Отписаться можно в любой момент

**✅ Критерий готовности:** Уведомления работают, @mentions создают их, колокольчик показывает badge

---

## ФАЗА 8: Активность и статистика

### 8.1 Activity Feed — Routes
- `GET /activity` — глобальная лента активности (все доски пользователя)
- `GET /boards/{slug}/activity` — лента активности по доске
- `GET /boards/{slug}/cards/{card_id}/activity` — активность по карточке (в модалке)

### 8.2 Activity Feed — данные
- Извлекается из `sys_audit_log`
- Формат: "[Время] [Пользователь] [действие] [объект]"
- Примеры действий: created board, renamed column, created card, moved card X → Y, added label, uploaded file, commented, completed card, assigned user, changed priority, voted, checked checklist item
- Группировка по дням, бесконечный скролл (HTMX load-more)

### 8.3 Stats Dashboard
- `GET /stats` — общая статистика
- `GET /stats/users/{user_id}` — статистика по конкретному пользователю
- `GET /stats/boards/{slug}` — статистика по доске
- `GET /api/stats/activity-data` — JSON для графиков

### 8.4 Stats — метрики
**По пользователю:**
- Карточки по статусам (в работе / завершено / просрочено)
- Активность по дням (bar chart — действия за день)
- Топ действий (pie: created, moved, commented, completed, etc.)
- Среднее время завершения карточки (from created to completed)
- Throughput: карточки завершено по неделям (line chart)

**По доске:**
- Карточек по колонкам (bar chart)
- Карточек по приоритету (doughnut)
- Карточек по исполнителю (bar chart)
- Прогресс доски (% завершённых, doughnut)
- Throughput: создано/завершено в неделю (line chart, две линии)
- Cumulative Flow Diagram (карточек по колонкам по дням — area chart)
- Cycle time: среднее время от создания до завершения

**Графики:** Chart.js (как в Open ERP)

**✅ Критерий готовности:** Есть лента активности и страница статистики с графиками

### 8.5 Post-audit hardening
- Подключить `log_audit` ко всем create/update/delete/move действиям: доски, колонки, карточки, метки, комментарии, вложения, чек-листы, watch/unwatch.
- Довести статистику до полного критерия готовности: Chart.js, `GET /stats/users/{user_id}`, `GET /stats/boards/{slug}`, `GET /api/stats/activity-data`.
- Добавить проверку доступа и принадлежности объекта к доске во всех POST/JSON маршрутах, особенно drag/drop, вложения, метки, чек-листы и watch/unwatch.
- Расширить regression tests на изоляцию данных: активность, статистика, календарь, вложения, поиск, уведомления.
- Добавить тесты на viewer/editor/owner права для read-only и mutating операций.

---

## ФАЗА 9: Управление пользователями и архив

### 9.1 User Management — Routes (admin only)
- `GET /users` — список пользователей
- `GET /users/new` — форма создания
- `POST /users/new` — создать (email, name, password, role)
- `GET /users/{user_id}/edit` — форма редактирования
- `POST /users/{user_id}/edit` — обновить (имя, роль, is_active)
- `POST /users/{user_id}/reset-password` — сбросить пароль
- `POST /users/{user_id}/deactivate` — деактивировать
- `POST /users/{user_id}/activate` — активировать

### 9.2 Профиль пользователя
- `GET /profile` — свой профиль (имя, email, avatar color, bio, смена пароля)
- `POST /profile` — обновить профиль
- `POST /profile/password` — сменить пароль
- `POST /profile/preferences` — настройки (email notifications on/off, dark mode и т.д.)

### 9.3 Архив
- `GET /archive` — страница архива:
  - Вкладка "Доски" — архивированные доски → восстановить / удалить
  - Вкладка "Колонки" — архивированные колонки (по доске) → восстановить / удалить
  - Вкладка "Карточки" — архивированные карточки (по доске) → восстановить / удалить
- `POST /archive/boards/{id}/restore` — восстановить доску
- `POST /archive/columns/{id}/restore` — восстановить колонку
- `POST /archive/cards/{id}/restore` — восстановить карточку
- Архивированные объекты не видны в обычных view, но данные сохраняются

### 9.4 Кастомные поля (Custom Fields)
```
custom_fields
  id, board_id (FK), name, type (text/number/date/dropdown/checkbox),
  options (JSON array for dropdown), position (int), created_at

custom_field_values
  id, card_id (FK), field_id (FK), value (text)
  Index: (card_id, field_id)
```
- Настройка полей на уровне доски
- Значения в модалке карточки (правая колонка)
- Фильтрация по кастомным полям на доске

**✅ Критерий готовности:** Admin управляет пользователями, архив работает с восстановлением

---

## ФАЗА 10: UX-полировки

### 10.1 Стилистика (1:1 с Open ERP)
- **Шрифты:** Fira Sans (body), Fira Code (числа)
- **Сайдбар:** тёмно-синий (#1E3A8A), белый текст, amber акцент
- **Контент:** светлый фон (#F8FAFC), белые карточки с border (#E2E8F0)
- **Цвета primary:** #1E40AF (DEFAULT), #3B82F6 (light), #1E3A8A (dark)
- **Accent:** #F59E0B
- **Rounded corners:** rounded-xl для карточек, rounded-lg для кнопок
- **Тонкие скроллбары** (как в Open ERP)
- **Мобильный drawer** сайдбара

### 10.2 Topbar (новое — для поиска и уведомлений)
- На всех страницах сверху: лого/хлебные крошки слева, поиск по центру, колокольчик + аватар справа
- Поиск: input с live-dropdown (Alpine.js)
- Колокольчик: badge с непрочитанными

### 10.3 Kanban-специфичные стили
- Колонки: bg-slate-100, min-width 300px, rounded-xl
- Карточки: bg-white, shadow-sm, hover:shadow-md, rounded-lg
- Цветные полоски приоритетов слева
- Метки: маленькие rounded-full бейджи
- Аватары: rounded-full, 24px в карточке, 32px в модалке

### 10.4 Responsive
- Desktop (≥1024px): полный канбан, горизонтальный скролл колонок
- Tablet (768-1023px): сайдбар collapse, 2-3 колонки видны
- Mobile (<768px): вертикальный скролл колонок, drawer меню

### 10.5 Интерактив
- Toast-уведомления при действиях (Alpine.js)
- Confirmation dialogs перед удалением (Alpine.js modal)
- Empty states с иконками и подсказками
- Skeleton loading при HTMX-запросах
- Keyboard shortcuts: N (new card), B (board switch), / (search), Esc (close modal), Space (quick assign)

### 10.6 Card aging
- Если карточка не обновлялась >7 дней → слегка тускнеет (opacity-90)
- Если >14 дней → opacity-75 + бейдж "💤"
- Включается/выключается в настройках доски

### 10.7 Тёмная тема (опционально)
- CSS variables для цветов
- Toggle в profile/preferences
- Tailwind dark: variants
- Сохранение в user preferences (БД)

**✅ Критерий готовности:** Выглядит и ощущается как готовый продукт

---

## ФАЗА 11: Финализация

### 11.1 README.md
- Описание проекта
- Скриншоты
- Быстрый старт (install, init-db, seed-demo, run)
- Конфигурация (env vars)
- Команды CLI
- Структура проекта
- Roadmap

### 11.2 Тесты
- conftest: fixtures для engine, client, auth
- test_auth: login, logout, permissions
- test_boards: CRUD, membership, archiving
- test_cards: CRUD, move, complete, assign, copy, move-to-board
- test_checklists: CRUD, toggle, progress
- test_labels: CRUD, assign to card
- test_attachments: upload, download, delete, cover
- test_comments: CRUD, @mention parsing
- test_search: global search across boards
- test_notifications: triggers, read/unread, watch
- test_stats: данные статистики
- test_archive: archive + restore
- test_voting: vote/unvote

### 11.3 .gitignore
- data/, uploads/, .venv/, __pycache__/, *.egg-info/

### 11.4 Demo data (seed-demo)
- 2 пользователя: admin@example.local (admin), manager@example.local (member)
- 1 доска: "Product Development" с фоном
- 4 колонки: Backlog, In Progress, Review, Done (с WIP-лимитами)
- 10-12 карточек с разными приоритетами, метками, исполнителями, due dates
- Метки: Bug (red), Feature (green), Urgent (orange), Docs (blue), Idea (purple)
- Чек-листы на нескольких карточках
- Несколько комментариев с @mentions
- Несколько вложений (тестовые изображения)
- Голосование на паре карточек
- Уведомления для demo

### 11.5 Экспорт доски
- `GET /boards/{slug}/export?format=json` — JSON (все данные доски: колонки, карточки, метки, комментарии, чек-листы, вложения metadata)
- `GET /boards/{slug}/export?format=csv` — CSV (карточки с основными полями)
- Импорт: `POST /boards/import` — из JSON файла

### 11.6 Шаблоны (базовые)
- `GET /templates` — список шаблонов досок
- `POST /boards/{slug}/save-template` — сохранить доску как шаблон
- `POST /boards/from-template/{template_id}` — создать доску из шаблона
- Предустановленные шаблоны: Kanban Basic, Sprint Planning, Bug Tracker, Content Calendar
- Шаблоны карточек: `POST /cards/{card_id}/save-template`, `POST /boards/{slug}/cards/from-template`

---

## Порядок реализации (summary)

| # | Фаза | Оценка (циклов) | Зависимости |
|---|------|-----------------|-------------|
| 0 | Scaffold | 1 | — |
| 1 | Auth + Users | 1 | 0 |
| 2 | Boards | 1 | 1 |
| 3 | Columns | 1 | 2 |
| 4 | Cards (ядро) + DnD | 2 | 3 |
| 5 | Labels + Comments + Attachments + Voting | 2 | 4 |
| 5.5 | Checklists (Subtasks) | 1 | 4 |
| 6 | Global Search + Filters + Calendar | 1.5 | 4, 5, 5.5 |
| 7 | Notifications + Watch + @mentions | 1.5 | 5 |
| 8 | Activity + Stats | 1.5 | 4, 5, 5.5 |
| 9 | User Mgmt + Archive + Custom Fields | 1.5 | 1, 4 |
| 10 | UX Polish (styles, toasts, shortcuts, card aging) | 1 | all |
| 11 | Finalize (README, tests, demo, export, templates) | 1.5 | all |

**Итого: ~16 циклов работы**

---

## Принятые решения

1. **Без external JS framework** — HTMX + Alpine.js + SortableJS (минимум зависимостей)
2. **Tailwind CDN** — без build step
3. **SQLite по умолчанию** — опционально PostgreSQL
4. **Server-rendered** — Jinja2 + HTMX (не SPA)
5. **Drag-and-drop** — SortableJS + HTMX POST
6. **Файлы на диске** — uploads/ директория
7. **Multi-board** — много досок, каждая со своими колонками/карточками/метками
8. **Роли**: admin (все доски), owner/editor/viewer на уровне board_member
9. **Архив вместо удаления** — soft-delete с возможностью восстановления
10. **Глобальный поиск** — SQL LIKE (FTS опционально позже)
11. **Уведомления** — in-app (колокольчик), email опционально
12. **@mentions** — парсинг в комментариях с auto-link и уведомлением
13. **Чек-листы** — несколько на карточку, с назначениями и прогрессом
14. **Календарный вид** — toggle Board/Calendar по due_date
15. **Кастомные поля** — на уровне доски, типы: text/number/date/dropdown/checkbox
16. **Card aging** — визуальное устаревание карточек
17. **WIP-лимиты** — soft/hard mode на колонку
