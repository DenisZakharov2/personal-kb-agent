---
name: kb-agent
description: "Локальный ИИ-агент для базы знаний в Obsidian. Собирает материалы из Telegram, YouTube, RSS, веб-страниц, email, X (Twitter) и локальных папок (плюс импорт из Pocket/Obsidian/Notion), суммаризирует через LLM, предоставляет поиск (FTS5/semantic/hybrid), граф знаний, долговременную память и MCP-доступ."
version: "0.8.1"
---

# Навык kb-agent для внешних ИИ-агентов

Этот файл позволяет Hermes, Claude Code, OpenClaw, Kimi Claw и другим агентам
подключаться к локальной базе знаний через MCP-сервер `kb-agent`.

## Описание
`kb-agent` — локальный ИИ-агент для базы знаний в Obsidian. Он собирает материалы
из Telegram, YouTube, RSS-фидов, веб-страниц, email, X (Twitter) и локальных папок (а также поддерживает импорт из Pocket, Obsidian и Notion), суммаризирует их через LLM,
сохраняет заметки с YAML frontmatter и предоставляет поиск (FTS5, семантический, гибридный), граф знаний и долговременную память.

## Доступ через MCP
MCP-сервер запускается командой:
```bash
kb-agent mcp-serve
```

## Доступные инструменты

### 1. Read-only (доступны сразу)

`kb_search`, `kb_get_note`, `kb_get_insights`, `kb_sources_status`, `kb_list_proposals`, `kb_get_proposal`, `kb_recall`, `kb_context_pack`, `kb_semantic_search`, `kb_hybrid_search`, `kb_ask_with_sources`, `kb_get_entity`, `kb_graph_neighbors`, `kb_metrics`, `kb_pull_proactive_insights`.

#### kb_search
Поиск по заметкам базы знаний через FTS5 с пагинацией.
Параметры:
- `query` (строка, обязательный) — поисковый запрос
- `limit` (целое, 1-20, по умолчанию 5) — максимум результатов на страницу
- `cursor` (целое, по умолчанию 0) — смещение для пагинации

#### kb_get_note
Получение содержимого заметки по её ID (содержимое обёрнуто в `<untrusted_note>`).
Параметры:
- `note_id` (строка, обязательный) — идентификатор заметки

#### kb_ask_with_sources
Ответ на вопрос по базе знаний с цитированием заметок `[[note_id|title]]`.

#### kb_metrics
Снимок метрик базы знаний (заметки, очередь, embeddings, память, feedback, LLM-латентность) — в `structuredContent`.

#### kb_get_insights / kb_sources_status / kb_list_proposals / kb_get_proposal
Инсайты базы знаний, статус источников и просмотр предложений self-improve (`proposed` / `confirmed` / `applied` / `rejected` / `failed`).

### 2. Прямые write-инструменты памяти и генерации (без `confirm`, с rate limit)

- `kb_remember` — `content` (обязательный), `tags`, `importance` (1–5), `session_id`, `ttl_days`
- `kb_forget` — `memory_id` (обязательный)
- `kb_summarize_session` — `session_id` (обязательный): суммаризация фактов сессии
- `kb_detect_contradictions` — `topic` (необязательно): поиск противоречий LLM и запись связей `contradicts`
- `kb_digest` — генерация дайджеста за период (при сохранении пишет файл в vault)
- `kb_moc` — генерация карты содержания (Map of Content) в vault
- `kb_export_graph` — `format` (`json` | `obsidian`, по умолчанию `json`): экспорт графа в `vault/Graph/`
- `kb_draft_note` — создание черновика заметки в vault с дедупликацией и индексацией
- `kb_ingest_url` — безопасное извлечение URL (`safe_fetch_bytes`) и постановка в `raw_queue`
- `kb_link_notes` — создание явной связи между двумя заметками в графе знаний

### 3. Pending write-инструменты (требуют подтверждения человеком)

Каждый вызов создаёт pending-запрос и возвращает `change_id`. Изменение применяется только
после явного подтверждения человеком через `kb-agent confirm <change_id>`:

- `kb_add_source` — `source_type` (`telegram` | `youtube` | `rss` | `local_files` | `web` | `email` | `pocket` | `x`), `channel`/`url`/`path`, `enabled`
- `kb_remove_source` — `source_id`
- `kb_enable_source` — `source_id`, `enabled`
- `kb_update_profile` — `updates` (объект с полями профиля)
- `kb_revert_prompt` — `prompt_name`, `version` (необязательно)
- `kb_reject_proposal` — `proposal_id`, `reason` (необязательно)
- `kb_propose_merge` — `keep_note_id`, `drop_note_id` (обязательные), `reason`
- `kb_append_to_note` — `note_id`, `text` (обязательные): предложение на дописывание блока в заметку

## Проактивные авто-инсайты (v0.7.0)

### Новые MCP-ресурсы
- `kb://insights/unread` — текущие настройки и до 5 непрочитанных проактивных инсайтов (только не-приватные, текст в `<untrusted_note>`).
- `kb://projects/{slug}/insights` — активные и последние 10 инсайтов по проекту `{slug}`.

### Новые MCP-инструменты
- `kb_configure_proactive_insights` (Direct Write) — настройка пресета (`off` / `quiet` / `balanced` / `research` / `custom`), каналов (`mcp_session_start`, `digest`, `webui`, `manual_only`), триггеров и порогов.
- `kb_pull_proactive_insights` (Read / Light-state) — получение непрочитанных инсайтов (при `mark_shown=true` увеличивает `shown_count`, после 2 показов переводит в `shown`).
- `kb_ack_insight` (Direct Write) — фиксация реакции (`useful`, `already_known`, `irrelevant`, `snoozed`) с адаптивной калибровкой порогов.
- `kb_upsert_project_context` (Direct Write) — фиксация контекста проекта (`goal`, `chosen_approach`, `known_risks`, `open_questions`, `constraints`, `key_entities`, `related_topics`). Не изменяет `user_profile.yaml`.

### Правило проактивного поведения ИИ-агента
- **Первый запуск (`onboarding_completed == false`):** один раз мягко спросить пользователя, хочет ли он получать авто-инсайты по проектам, предложить 4 пресета (`off` / `quiet` / `balanced` / `research`) и каналы доставки, и сохранить выбор через `kb_configure_proactive_insights`.
- **Если `enabled == false` или `mcp_session_start` не входит в `delivery_channels`:** никогда не прерывать пользователя авто-инсайтами в чате.
- **В начале новой рабочей сессии** (при включённом `mcp_session_start`, один раз за сессию) тихо прочитать `kb://insights/unread` (или вызвать `kb_pull_proactive_insights(limit=2)`).
- **Если есть инсайт с `severity == "urgent"` или `utility_score >= 0.78`, совпадающий с текущей задачей:** кратко упомянуть его в 2–3 строках (суть + ссылки на заметки) и предложить оценить (*«Полезно / Уже знаю / Отложить»*).
- **В ходе работы над проектом:** при фиксации выбранного подхода, новых ограничений или встреченных проблем тихо обновлять `chosen_approach` и `known_risks` через `kb_upsert_project_context`.
- **Если релевантных инсайтов нет:** ничего не писать про проверку базы.

## Пример использования (Cursor / Claude Code)
Добавьте в `.cursor/mcp.json`:
```json
{
  "mcpServers": {
    "kb-agent": {
      "command": "kb-agent",
      "args": ["mcp-serve"]
    }
  }
}
```

## Ограничения
- Приватные заметки и источники исключены из MCP-ответов по умолчанию
- Критичные изменения (источники, профиль, промпты, слияние заметок, отклонение предложений) применяются только после `kb-agent confirm <change_id>`
- Опциональный локальный Web UI (`kb-agent webui`) поддерживает просмотр заметок, а также защищённые CSRF POST-действия (подтверждения, оценки, реакции и настройки проактивных инсайтов; для не-loopback адресов требуется `KB_WEBUI_TOKEN`)

## Репозиторий
https://github.com/DenisZakharov2/personal-kb-agent
