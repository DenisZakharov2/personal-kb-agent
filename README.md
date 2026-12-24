# Второй мозг (`personal-kb-agent`)

> Ваш личный ИИ-помощник, который собирает полезное из Telegram, YouTube, статей и документов, раскладывает по полочкам в Obsidian и служит долговременной памятью для ваших ИИ-агентов.

[License: MIT](LICENSE) [Python 3.10+](https://python.org) [Obsidian](https://obsidian.md) [MCP Ready](https://modelcontextprotocol.io)

## Что это делает

`personal-kb-agent` автоматически собирает материалы из ваших источников (Telegram-каналы, YouTube, RSS, веб-страницы, почта, X/Twitter, локальные файлы), делает ИИ-конспект и сохраняет структурированные заметки в ваш Obsidian-vault. Заметки связываются между собой, индексируются для поиска (FTS5 + семантический и гибридный поиск) и доступны любому ИИ-агенту (Cursor, Claude Code, OpenCode, Hermes) через MCP.

Все данные хранятся **у вас локально** — в обычных Markdown-файлах и SQLite.

## Возможности

- **7 источников:** Telegram, YouTube, RSS, веб-страницы, email, X/Twitter, локальные файлы.
- **Конвейер обработки:** сбор → фильтр релевантности → суммаризация LLM → запись в vault → индексация → каталог и дайджест.
- **Поиск и ответы:** FTS5, семантический и гибридный поиск, `kb-agent ask` с цитатами.
- **Граф знаний и инсайты:** связи заметок, сущности, противоречия, проактивные инсайты, MOC и дайджесты.
- **Долговременная память:** факты с namespace, сессиями и TTL, доступные через MCP.
- **MCP-сервер:** 36 инструментов, безопасная модель подтверждений (human-in-the-loop).
- **Web UI:** локальный интерфейс с Bearer-токеном и CSRF-защитой.
- **Обратная связь и самоулучшение:** оценки заметок, версии промптов, предложения изменений.

## Быстрый старт

```bash
git clone https://github.com/DenisZakharov2/personal-kb-agent.git
cd personal-kb-agent
pip install -e .
cp .env.example .env
# отредактируйте .env: укажите KB_VAULT_PATH и ключ LLM
kb-agent interview init
kb-agent process run
kb-agent ask "Что интересного собралось?"
```

### Установка и extras

```bash
pip install -e .                  # базовая установка (включая yt-dlp)
pip install -e ".[semantic]"      # sentence-transformers для семантического поиска
pip install -e ".[rerank]"        # CrossEncoder для реранкинга
pip install -e ".[webui]"         # FastAPI + uvicorn для kb-agent webui
pip install -e ".[telegram]"      # Telethon (fallback-сбор Telegram)
pip install -e ".[otel]"          # OpenTelemetry-трейсы
pip install -e ".[dev]"           # тесты, ruff, mypy, pip-audit и др.
```

### Основные переменные `.env`

| Переменная | Назначение | Пример |
|------------|------------|--------|
| `KB_VAULT_PATH` | Путь к Obsidian-vault | `/home/user/Documents/KB` |
| `KB_TELEGRAM_CHANNELS` | Telegram-каналы через запятую | `example_tg_channel` |
| `KB_YOUTUBE_CHANNELS` | YouTube-каналы (полные URL) | `https://youtube.com/@example` |
| `KB_LLM_PROVIDER` | Провайдер LLM | `openai`, `kimi`, `ollama`, `openrouter` |
| `KB_OPENAI_API_KEY` | API-ключ провайдера | `sk-...` |
| `KB_OPENAI_BASE_URL` | Базовый URL API | `https://api.openai.com/v1` |
| `KB_LOCAL_PROCESSING_MODE` | Запрет отправки данных внешнему LLM | `true`/`false` |
| `KB_REDACT_FIELDS` | Поля для редакции перед отправкой LLM | `email,phone,canonical_url` |
| `KB_REDACT_SOURCES` | Источники, контент которых исключается из LLM | `tg_private_chan` |

Полный список — в `.env.example` и [SECURITY.md](SECURITY.md).

## Основные команды

| Задача | Команда |
|--------|---------|
| Собрать материалы и сделать конспекты | `kb-agent process run` |
| Сохранить статью/видео по ссылке | `kb-agent capture "https://..."` |
| Задать вопрос по базе | `kb-agent ask "Ваш вопрос"` |
| Поиск по заметкам | `kb-agent search "запрос"` |
| Дайджест за неделю | `kb-agent digest --period weekly` |
| Карта знаний (MOC) | `kb-agent moc --all` |
| Карточки Anki | `kb-agent flashcards export` |
| Веб-интерфейс | `kb-agent webui` |
| Добавить источник | `kb-agent sources add telegram <канал>` |
| Подтвердить pending-изменение | `kb-agent confirm <change_id>` |
| MCP-сервер для ИИ-агентов | `kb-agent mcp-serve` |
| Переиндексация эмбеддингов | `kb-agent reindex-embeddings` |

### Коды возврата `kb-agent process run`

| Код | Значение | Когда возвращается |
|-----|----------|--------------------|
| `0` | Успех | Все источники собраны без ошибок, очередь обработана без сбоев |
| `1` | Ошибка сбора/обработки | Есть ошибка хотя бы одного источника или сбой обработки очереди (частичный успех считается ошибкой) |
| `2` | Критическая ошибка конфигурации | Не удалось загрузить конфигурацию (нет профиля, неверные пути и т. п.) |

При ошибке CLI выводит блок **Source Collection Errors:** с `source_id` и текстом ошибки по каждому источнику и отдельный блок **Queue Processing Errors**, если `processing_failed > 0`. В JSON-режиме (`--json`) возвращаются поля `health` (статус по источникам) и `summary` (итоги).

## Подключение к ИИ-агенту (MCP)

Добавьте в конфиг вашего агента (например, `.cursor/mcp.json`):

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

### Модель прав MCP-инструментов (36 инструментов)

**Read-only (доступны сразу, 15):** `kb_search`, `kb_get_note`, `kb_get_insights`, `kb_sources_status`, `kb_list_proposals`, `kb_get_proposal`, `kb_recall`, `kb_context_pack`, `kb_semantic_search`, `kb_hybrid_search`, `kb_ask_with_sources`, `kb_get_entity`, `kb_graph_neighbors`, `kb_metrics`, `kb_pull_proactive_insights`.

**Direct write / генерация в vault (13, с rate limit и проверкой приватности):** `kb_remember`, `kb_forget`, `kb_summarize_session`, `kb_detect_contradictions`, `kb_digest`, `kb_moc`, `kb_export_graph`, `kb_configure_proactive_insights`, `kb_ack_insight`, `kb_upsert_project_context`, `kb_draft_note`, `kb_ingest_url`, `kb_link_notes`.

**Human-confirmed pending writes (8, применяются только через `kb-agent confirm <change_id>`):** `kb_add_source`, `kb_remove_source`, `kb_enable_source`, `kb_update_profile`, `kb_revert_prompt`, `kb_reject_proposal`, `kb_propose_merge`, `kb_append_to_note`.

Чтение и поиск доступны сразу; критичные изменения (источники, профиль, промпты, слияния заметок) создают pending-запрос и применяются только после вашего подтверждения через `kb-agent confirm <id>`.

## Безопасность и приватность

- **Приватность по умолчанию:** приватные заметки и источники (`is_private`) исключаются из MCP-ответов, графа, инсайтов, дайджестов и MOC, если явно не разрешено обратное.
- **Локальный режим:** `KB_LOCAL_PROCESSING_MODE=true` разрешает только локальные провайдеры (`ollama`, `local`, `custom` с loopback-адресом); с внешним провайдером запрос к LLM не выполняется.
- **Редакция данных:** `KB_REDACT_FIELDS` и `KB_REDACT_SOURCES` исключают чувствительные поля и целые источники из запросов к внешнему LLM.
- **SSRF-защита:** внешние HTTP-запросы к пользовательским URL идут через `kb_agent/utils/net_security.py` (`validate_public_url`, `safe_fetch_bytes`) с проверкой каждого редиректа, блокировкой приватных/loopback IP, `trust_env=False` и фиксацией проверенного IP (защита от DNS rebinding).
- **Недоверенный контент:** содержимое заметок для LLM и MCP оборачивается в `<untrusted_note>...</untrusted_note>` с экранированием атрибутов и нейтрализацией закрывающего тега; `PromptScanner` применяется к пользовательским данным, но не к `system`-промптам; при включённом LLM-judge сбой сканера закрывает запрос (fail-closed).
- **Human-in-the-loop:** в MCP нет инструмента подтверждения; pending-изменения применяются только человеком через CLI. При подтверждении/отклонении проверяются `payload_hash`, `revision` и срок действия.
- **Web UI:** привязка к loopback по умолчанию, Bearer-токен `KB_WEBUI_TOKEN` для не-loopback адресов, CSRF double-submit (токен только через заголовок/тело, не через query), заголовки безопасности с CSP nonce.
- **Транзакции SQLite:** многошаговые изменения выполняются в `BEGIN IMMEDIATE` с `SAVEPOINT` и потокобезопасным `RLock`; бэкап — только через `backup()` или после `PRAGMA wal_checkpoint(TRUNCATE)`.
- **Состояние в CI:** артефакт `kb-state.enc` шифруется ключом `KB_STATE_ENCRYPTION_KEY` (AES-256-CBC + PBKDF2, retention 7 дней); без ключа состояние не сохраняется.

Подробности — в [SECURITY.md](SECURITY.md) и [AGENTS.md](AGENTS.md).

## Архитектура

```text
kb_agent/
├── sources/      # коллекторы: telegram, youtube, rss, local_files, web, email, x
├── processing/   # pipeline, llm_client, privacy
├── storage/      # state (SQLite WAL + FTS5), vault, pending, catalog, migrations
├── core/         # embeddings, search, memory, digest, insights, graph, contradictions
├── agents/mcp/   # MCP-сервер: registry, resources, tools_*
├── cli/          # Typer CLI (kb-agent ...)
├── webui/        # FastAPI Web UI
└── utils/        # net_security, prompt_security, logger, language, frontmatter
```

**Стек:** Python 3.10+, SQLite + FTS5, Pydantic v2, Typer, Rich, httpx, MCP, PyYAML. Опциональные extras: `semantic`/`rerank` (sentence-transformers), `webui` (FastAPI), `telegram` (Telethon), `otel` (OpenTelemetry).

## Лицензия

MIT — см. [LICENSE](LICENSE).
