# ТЗ 04 — Трек D: Развитие UX для человека / Second Brain 2.0 (`v0.6.0`)

**Предусловие:** Треки B (`v0.5.0`) и C (`v0.5.5`) завершены.

---

## D1. Двусторонняя синхронизация с Obsidian Vault (`kb-agent sync`)

### Схема БД
```sql
CREATE TABLE IF NOT EXISTS vault_sync_state (
    file_path TEXT PRIMARY KEY,          -- относительный путь от vault_dir
    note_id TEXT,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    last_synced_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

### Алгоритм `VaultSynchronizer` (`kb_agent/core/vault_sync.py`)
1. Рекурсивно обходит `vault_dir/**/*.md` (игнорируя `.obsidian/`, `.trash/`, `Digests/`, `Graph/`, `MOC.md`, симлинки за пределы `vault_dir`).
2. **Быстрая проверка (fast path):** сравнивает `stat().st_mtime_ns` с `vault_sync_state.mtime_ns`; если совпадает — пропускает файл (обеспечивает < 1 с на 5 000 файлов).
3. Если `mtime_ns` изменился — считает SHA-256:
   - Если хэш совпадает — обновляет только `mtime_ns`.
   - Если хэш изменился — парсит YAML frontmatter и тело через `VaultManager.parse_note`:
     - Обновляет `title`, `topic`, `tags`, `content`, `is_private`, `is_archived` в `notes` и `notes_fts`.
     - Извлекает все `[[note_id|...]]` и `[[Title]]` из текста и синхронизирует связи `link_type='manual'` в `note_links`.
     - Пересчитывает `note_chunks` и `note_embeddings` только для этой заметки.
4. **Удалённые файлы:** файлы, присутствующие в `vault_sync_state`, но исчезнувшие с диска, помечаются `is_archived = 1` в `notes` и удаляются из `vault_sync_state`.
5. **Политика конфликтов (Human-First):** если `pipeline` пытается обновить заметку, чей файл на диске имеет SHA-256 отличный от `vault_sync_state.sha256`, пайплайн **не перезаписывает** правки человека, а сохраняет свою версию в `<stem>.agent-update.md` и создаёт запись в `pending_changes`.
6. **CLI:** `kb-agent sync [--watch --interval 5]`.

### Критерии готовности (DoD) D1
- [ ] Ручное выставление `is_private: true` в Obsidian после `kb-agent sync` немедленно скрывает заметку в `kb_search`, `kb_context_pack` и `kb://notes/{id}`.
- [ ] Ручная ссылка `[[note_b]]` в Obsidian появляется в `note_links` (`link_type='manual'`).
- [ ] Бенчмарк инкрементального прохода по 5 000 неизменённым файлам ≤ 1.0 с.

---

## D2. Интерактивный Web UI (`kb_agent/webui/`)

### Архитектура
Разбить `kb_agent/webui/app.py` на пакет `kb_agent/webui/` (`app.py`, `routes_api.py`, `routes_ui.py`, `security.py`, `templates/`). Использовать серверный рендер + минимальный локальный JS/HTMX (без внешних CDN — строго соблюдать CSP `default-src 'self'`).

### Новые эндпоинты

| Метод и путь | Назначение | Безопасность |
|---|---|---|
| `GET /pending` и `GET /api/pending` | Список активных `pending_changes` с diff-превью | Loopback / Bearer |
| `POST /api/pending/{id}/approve` | Подтверждение через `PendingManager.confirm_change(id)` | + CSRF double-submit token |
| `POST /api/pending/{id}/reject` | Отклонение через `PendingManager.reject_change(id)` | + CSRF double-submit token |
| `GET /notes/{note_id}` | HTML-страница заметки с Markdown-рендером, связями, противоречиями и виджетом оценки 1–5 | `is_private=0` по умолчанию (или явный флаг локальной сессии) |
| `POST /api/notes/{note_id}/feedback` | Сохранение оценки 1–5 и комментария в `feedback` | + CSRF token |
| `GET /api/graph?topic=...&limit=200` | Подграф знаний (nodes/edges) для интерактивной визуализации | `include_private=False` |
| `GET /api/stats/llm` | Агрегаты из `generation_log`: вызовы, ошибки, латентность, токены по дням и моделям | Только агрегаты |

### Критерии готовности (DoD) D2
- [ ] Все `POST`-маршруты отклоняют запросы без валидного CSRF-токена (`403 Forbidden`).
- [ ] `POST /api/pending/{id}/approve` использует те же `BEGIN IMMEDIATE` + `SAVEPOINT` гарантии, что и CLI `kb-agent confirm`.
- [ ] В HTML-шаблонах нет внешних скриптов/шрифтов; заголовки CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` сохранены.

---

## D3. Entity Resolution (нормализация сущностей графа)

### Схема БД
```sql
CREATE TABLE IF NOT EXISTS entity_aliases (
    alias_norm TEXT PRIMARY KEY,
    canonical_entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

### Логика (`kb_agent/core/entity_resolution.py`)
1. `normalize_entity_name(raw: str) -> str`: `strip()`, схлопывание пробелов, `casefold()`, удаление лишней пунктуации.
2. При сохранении сущности в `save_note_facts`: сначала ищем `alias_norm` в `entity_aliases`; если найдено — привязываем заметку к `canonical_entity_id`.
3. Команда `kb-agent graph deduplicate [--threshold 0.92 --auto-threshold 0.96]`:
   - Считает эмбеддинги уникальных имён сущностей;
   - Пары со сходством ≥ `auto_threshold` (или совпадающие после транслитерации/удаления пробелов) предлагает слить автоматически/в `pending_changes`;
   - Слияние переносит все записи `note_entities` на канонический ID и добавляет старое имя в `entity_aliases`.

### Критерии готовности (DoD) D3
- [ ] Заметки с сущностями `"OpenAI"`, `"Open AI"` и `"openai"` после нормализации/слияния возвращаются одним запросом `kb_get_entity("OpenAI")`.

---

## D4. Быстрый захват контента (`kb-agent capture`) и опциональные extras

1. **CLI-команда `kb-agent capture <target> [--now] [--topic ...]`:**
   - Если `<target>` начинается с `http://` или `https://` → валидация `validate_public_url` и постановка в `raw_queue` (`source_id='capture_url'`).
   - Если `<target>` — путь к существующему локальному файлу → чтение через `local_files` экстрактор (`.md`, `.txt`, `.pdf`, `.docx`, лимит 20 МБ, проверка симлинков).
   - Иначе → сохранение как быстрая текстовая заметка (`source_id='capture_text'`).
   - Флаг `--now` сразу прогоняет элемент через `Pipeline` до готовой заметки в vault.
2. **Опциональные extras в `pyproject.toml`:**
   - `bot = ["aiogram>=3.10,<4"]` — локальный Telegram-бот только для `KB_BOT_ALLOWED_USER_ID` (пересланные посты, ссылки, PDF, голосовые → `capture`).
   - `audio = ["faster-whisper>=1.0,<2"]` — локальная транскрибация `.mp3`/`.ogg`/`.m4a`/`.wav` в `local_files.py` и боте (при соблюдении `local_processing_mode`).

### Критерии готовности (DoD) D4
- [ ] `kb-agent capture` работает для URL, файла и текста без установки опциональных extras.
- [ ] Telegram-бот игнорирует любые сообщения от `user_id != KB_BOT_ALLOWED_USER_ID`.

---

## D5. Целевые брифинги и интервальное повторение (Active Recall)

1. **Целевой дайджест (`kb_agent/core/digest.py`):**
   - Подгружать поле `goals` (активные цели/проекты) из `user_profile.yaml` и передавать в промпт дайджеста, добавляя раздел `## Влияние на текущие цели`.
2. **Экспорт карточек повторения (`kb_agent/core/flashcards.py` + `kb-agent flashcards export`):**
   - Отбирать `key_claims` из заметок с `confidence >= 0.8` (и/или оценкой `feedback >= 4`), `is_private=0`.
   - Формат `--format markdown` (совместим с плагином Obsidian Spaced Repetition: `Q::A` + `[[note_id|title]]`).
   - Формат `--format anki` (TSV с полями `Front\tBack\tTags`, готовый к импорту в Anki).

### Критерии готовности (DoD) D5
- [ ] `kb-agent flashcards export --format anki --out cards.tsv` формирует валидный UTF-8 TSV без приватных заметок и с кликабельными ссылками на `note_id`.
