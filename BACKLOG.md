# Open Board — план доработок (post-0.1.0)

> Актуально на: июнь 2026  
> Базовый план фаз 0–11: [`open-board-plan.md`](open-board-plan.md)  
> Текущий релиз: **0.1.0** — все фазы закрыты в базовом объёме, **143 теста** проходят.

Документ фиксирует, что **ещё не сделано** или сделано **частично**, и предлагает порядок работ для версии **0.2.0**.

---

## Сводка по пробелам

| Область | Статус | Приоритет |
|---------|--------|-----------|
| Кастомные поля (Phase 9.4) | Схема БД есть, UI/логики нет | P1 |
| Audit log | ~52 вызова `log_audit`, покрытие неполное | P1 |
| Участники доски (`/members`) | ✅ Реализовано: add/remove/role на странице настроек доски | — |
| Архив: удаление навсегда | Только restore | P2 |
| Шаблоны карточек | Не реализованы | P2 |
| Экспорт/импорт вложений | JSON хранит metadata, файлы не переносятся | P2 |
| Копирование / перенос карточки между досками | Не реализовано | P2 |
| Тёмная тема | Поле `dark_mode` в `sys_users`, toggle в профиле нет | P3 |
| Keyboard shortcuts | Частично (`B`, `Esc`); нет `N`, `/`, `Space` | P3 |
| Расширение тестов | Нет `test_auth`, `test_boards`, `test_cards` и др. из плана | P2 |
| Ruff / качество кода | Много замечаний в `app.py` (длина строк, импорты) | P3 |
| CI (GitHub Actions) | Не настроен | P3 |

---

## P1 — функциональные пробелы v0.1

### 1. Кастомные поля на доске

**Цель:** настраиваемые поля на уровне доски + значения в карточке + фильтрация.

**Схема уже есть:** `custom_fields`, `custom_field_values` (`schema.py`).

**Задачи:**

- [ ] CRUD полей на доске (owner): text, number, date, dropdown, checkbox
- [ ] UI настроек полей (страница или секция в `/boards/{slug}/edit`)
- [ ] Редактирование значений в `card_modal.html` (правая колонка)
- [ ] Фильтры по custom fields в `board_view.html`
- [ ] Включить поля в экспорт JSON (`board_io.py`)
- [ ] Тесты: создание поля, сохранение значения, фильтр

**Критерий готовности:** admin/owner задаёт поле «Версия» (dropdown), заполняет на карточке, фильтрует доску.

---

### 2. Полное покрытие audit log

**Цель:** все значимые изменения попадают в `sys_audit_log` и видны в `/activity`.

**Сейчас:** `log_audit` вызывается выборочно; часть POST-маршрутов пишет только редирект.

**Задачи:**

- [ ] Инвентаризация всех POST/JSON-маршрутов в `app.py`
- [ ] Добавить `log_audit` для: колонки, метки, чек-листы, вложения, watch, голоса, assign/priority/due/complete
- [ ] Единый формат `before_json` / `after_json` для update-операций
- [ ] Тест: действие → запись в audit → видно на `/activity`

**Критерий готовности:** перемещение карточки, смена метки и загрузка файла отображаются в ленте.

---

### 3. Управление участниками доски

**Реализовано** (секция «Members» на странице настроек доски, тесты в `tests/test_bugfixes_members.py`):

- [x] Список участников и ролей — секция на `/boards/{slug}/edit` (вместо отдельного GET)
- [x] `POST /boards/{slug}/members/add` — добавить по email
- [x] `POST /boards/{slug}/members/{user_id}/remove`
- [x] `POST /boards/{slug}/members/{user_id}/role` — owner / editor / viewer
- [x] UI: секция «Members» на странице настроек доски
- [x] Проверки: нельзя удалить/понизить последнего owner; editor не меняет роли
- [x] Тесты доступа

**Критерий готовности:** owner добавляет пользователя как viewer, тот видит доску, но не редактирует.

---

## P2 — удобство и полнота продукта

### 4. Архив: удаление навсегда

**Сейчас:** `/archive` — restore для owner; delete отсутствует.

**Задачи:**

- [ ] `POST /archive/boards/{id}/delete` (каскад или soft-delete policy)
- [ ] `POST /archive/columns/{id}/delete`, `/archive/cards/{id}/delete`
- [ ] Confirmation dialog (Alpine.js) перед удалением
- [ ] Audit: `permanently deleted …`
- [ ] Тесты: только owner; после delete объект недоступен

---

### 5. Шаблоны карточек

**Из плана (Phase 11.6):**

- [ ] `POST /boards/{slug}/cards/{id}/save-template` — сохранить карточку (`is_template` / отдельная таблица)
- [ ] `POST /boards/{slug}/cards/from-template` — создать карточку из шаблона в колонке
- [ ] UI в модалке карточки
- [ ] Тесты

---

### 6. Копирование и перенос карточек

**Из плана (Phase 4), не реализовано:**

- [ ] `POST /boards/{slug}/cards/{id}/copy` — дубликат в той же колонке
- [ ] `POST /boards/{slug}/cards/{id}/move-to-board` — перенос на другую доску (editor+ на обеих)
- [ ] UI: меню действий на карточке
- [ ] Тесты изоляции между досками

---

### 7. Экспорт/импорт: вложения

**Сейчас:** JSON содержит metadata вложений; файлы на диске не упаковываются.

**Задачи:**

- [ ] Опция `format=zip` — JSON + каталог `files/`
- [ ] Импорт zip: восстановление файлов в `uploads/`
- [ ] Документация в README / user-manual

---

### 8. Расширение автотестов

**Есть:** smoke, search, stats, notifications, archive, users, profile, phase8 access, phase10, export, checklist.

**Добавить (из `open-board-plan.md` §11.2):**

- [ ] `test_auth.py` — login, logout, inactive user, redirect `next`
- [ ] `test_boards.py` — CRUD, archive, slug uniqueness
- [ ] `test_cards.py` — CRUD, move, complete, assign, priority, due
- [ ] `test_labels.py`, `test_attachments.py`, `test_comments.py`
- [ ] `test_voting.py`
- [ ] Покрытие custom fields и members после их реализации

**Цель:** ≥120 тестов, покрытие критичных POST-маршрутов.

---

## P3 — UX и инфраструктура

### 9. Тёмная тема

**Схема:** `sys_users.dark_mode` уже есть.

**Задачи:**

- [ ] Toggle в `/profile` → `POST /profile/preferences`
- [ ] CSS variables / Tailwind `dark:` в `base.html`
- [ ] Класс `dark` на `<html>` из preferences пользователя
- [ ] Тест preferences

---

### 10. Keyboard shortcuts

**Из Phase 10.5, частично:**

| Клавиша | Действие | Статус |
|---------|----------|--------|
| `B` | Dashboard | ✅ |
| `Esc` | Закрыть drawer | ✅ |
| `/` | Фокус на глобальный поиск | 🔲 |
| `N` | Новая карточка (на доске) | 🔲 |
| `Space` | Quick assign (на выбранной карточке) | 🔲 |

- [ ] Реализовать оставшиеся shortcuts в `base.html` / `board_view.html`
- [ ] Не срабатывать в input/textarea (уже есть паттерн для `B`)
- [ ] Подсказка «?» или footer с cheatsheet

---

### 11. UX-полировка (остатки Phase 10)

- [ ] Confirmation dialogs перед delete (доска, карточка, колонка) — сейчас часть без confirm
- [ ] Empty states с иконками (единообразие)
- [ ] Skeleton / `htmx-indicator` для HTMX-запросов
- [ ] Скриншоты в README обновить под текущий UI (`screenshots/`)

---

### 12. Качество кода и CI

- [ ] Прогнать `ruff check --fix` по `app.py`, разбить длинные строки
- [ ] Вынести часть маршрутов из монолитного `app.py` в `web/routes/` (опционально, при росте файла)
- [ ] GitHub Actions: `pytest` + `ruff` на push/PR
- [ ] Pre-commit hook (ruff + pytest fast subset)

---

## Рекомендуемый порядок (версии)

### v0.2.0 — «Команда и поля»

1. Участники доски (#3)  
2. Кастомные поля (#1)  
3. Audit log (#2)  
4. Тесты для нового (#8 частично)

### v0.2.1 — «Карточки и архив»

5. Архив delete (#4)  
6. Copy / move-to-board (#6)  
7. Шаблоны карточек (#5)

### v0.3.0 — «Полировка»

8. Экспорт zip (#7)  
9. Тёмная тема (#9)  
10. Shortcuts + confirm dialogs (#10, #11)  
11. CI (#12)

---

## Вне scope (не планировать без отдельного решения)

- Real-time / WebSocket (уведомления сейчас poll/refresh)
- Email-отправка (флаг `email_notifications` есть, SMTP нет)
- Мульти-организация / `org_id`
- Мобильное нативное приложение
- PostgreSQL-only фичи (full-text search вместо LIKE)

---

## Связанные файлы

| Файл | Назначение |
|------|------------|
| [`open-board-plan.md`](open-board-plan.md) | Исходный детальный план фаз 0–11 |
| [`README.md`](README.md) | Документация и краткий roadmap |
| [`user-manual.md`](user-manual.md) | Инструкция для пользователей (обновлять при новых фичах) |
| [`src/openboard/core/schema.py`](src/openboard/core/schema.py) | Схема БД |
| [`src/openboard/web/app.py`](src/openboard/web/app.py) | Все маршруты (монолит) |

---

*При закрытии пункта — отмечать `[x]` и при необходимости переносить краткую заметку в README §Roadmap.*
