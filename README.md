# Второй мозг (`personal-kb-agent`)

**Язык:** [Русский](README.md) | [English](https://github.com/DenisZakharov2/personal-kb-agent/blob/main/README.en.md)

> Личный ИИ-помощник, который собирает полезное из Telegram, YouTube, RSS, статей, почты и документов, раскладывает по полочкам в Obsidian и служит долговременной памятью для ваших ИИ-агентов.

[![PyPI version](https://img.shields.io/pypi/v/personal-kb-agent.svg)](https://pypi.org/project/personal-kb-agent/)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20|%203.11%20|%203.12-green.svg)](https://python.org)
[![Obsidian](https://img.shields.io/badge/Obsidian-compatible-blueviolet)](https://obsidian.md)
[![MCP Ready](https://img.shields.io/badge/MCP-ready-orange)](https://modelcontextprotocol.io)

## Что это делает

`personal-kb-agent` автоматически собирает материалы из ваших источников (Telegram-каналы, YouTube, RSS, веб-страницы, почта, X/Twitter, локальные файлы), делает ИИ-конспект и сохраняет структурированные заметки в ваш Obsidian-vault. Заметки связываются между собой, индексируются для поиска (FTS5 + семантический и гибридный поиск) и доступны любому ИИ-агенту (Cursor, Claude Code, OpenCode, Hermes, Kimi Claw и др.) через MCP.

Все данные хранятся **у вас локально** — в обычных Markdown-файлах и SQLite.

## Возможности

- **7 источников:** Telegram, YouTube, RSS, веб-страницы, email, X/Twitter, локальные файлы.
- **Конвейер обработки:** сбор → фильтр релевантности → суммаризация LLM → запись в vault → индексация → каталог и дайджест.
- **Поиск и ответы:** FTS5, семантический и гибридный поиск (in-memory векторный индекс), `kb-agent ask` с цитатами.
- **Граф знаний и инсайты:** связи заметок, сущности, противоречия, проактивные инсайты, MOC и дайджесты.
- **Долговременная память:** факты с namespace, сессиями и TTL, доступные через MCP.
- **MCP-сервер:** 36 инструментов, MCP Resources и Prompts, безопасная модель подтверждений (human-in-the-loop).
- **Web UI:** локальный интерфейс с Bearer-токеном, CSRF-защитой и CSP nonce.
- **Обратная связь и самоулучшение:** оценки заметок, версии промптов, предложения изменений.
- **Надёжность и DX:** единый кэш тяжёлых сервисов (`RuntimeServices`), единый контракт ошибок `error_code`/`retryable`/`hint`, подконфиги `AppConfig`.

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
| `KB_LLM_TIMEOUT` | Таймаут запроса к LLM, сек | `60` |
| `KB_LLM_MAX_RETRIES` | Повторы при 429/5xx и сетевых ошибках | `2` |
| `KB_LOCAL_PROCESSING_MODE` | Запрет отправки данных внешнему LLM | `true`/`false` |
| `KB_REDACT_FIELDS` | Поля для редакции перед отправкой LLM | `email,phone,canonical_url` |
| `KB_REDACT_SOURCES` | Источники, контент которых исключается из LLM | `tg_private_chan` |
| `KB_LLM_JUDGE_ENABLED` | Вторая проверка LLM-judge при признаках инъекции | `true`/`false` |
| `KB_DIGEST_ENABLED` | Scheduled-дайджест в конце `process run` | `true`/`false` |
| `KB_DIGEST_SCHEDULE` | Период scheduled-дайджеста | `daily`/`weekly`/`all` |
| `KB_PROACTIVE_INSIGHTS_ENABLED` | Глобальный рубильник проактивных инсайтов | `true`/`false` |
| `KB_PROACTIVE_NOVELTY_MAX_SIM` | Порог Novelty Gate (0.5–0.99) | `0.85` |
| `KB_TELEGRAM_BOT_TOKEN` / `KB_TELEGRAM_CHAT_ID` | Доставка дайджеста в Telegram | токен / chat id |
| `KB_EMAIL_IMAP_HOST` / `USER` / `PASSWORD` | Доступ к источнику email | `imap.example.com` |
| `KB_WEBUI_TOKEN` | Bearer-токен Web UI для не-loopback адресов | `...` |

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
| Проактивные инсайты | `kb-agent insights config/scan/list/ack` |
| Проекты для инсайтов | `kb-agent projects list/add/pause/archive` |
| Синхронизация с Obsidian | `kb-agent sync [--watch]` |
| Метрики и обслуживание | `kb-agent metrics`, `kb-agent doctor`, `kb-agent backup` |
| Самоулучшение | `kb-agent self-improve ...` |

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

### Контракт ошибок MCP и CLI

Ошибки MCP возвращают `isError=true` и `structuredContent` с полями `error_code`, `message`, `retryable`, `hint` (плюс legacy-поле `code`). Ошибки CLI в `--json`-режиме содержат `error` (legacy-текст), `error_code`, `message`, `retryable`, `hint`. Значение `retryable=true` означает, что запрос можно безопасно повторить (например, `rate_limited`, `internal_error`, `extraction_error`).

## Безопасность и приватность

- **Приватность по умолчанию:** приватные заметки и источники (`is_private`) исключаются из MCP-ответов, графа, инсайтов, дайджестов и MOC, если явно не разрешено обратное.
- **Локальный режим:** `KB_LOCAL_PROCESSING_MODE=true` разрешает только локальные провайдеры (`ollama`, `local`, `custom` с loopback-адресом); с внешним провайдером запрос к LLM не выполняется.
- **Редакция данных:** `KB_REDACT_FIELDS` и `KB_REDACT_SOURCES` исключают чувствительные поля и целые источники из запросов к внешнему LLM.
- **SSRF-защита:** внешние HTTP-запросы к пользовательским URL идут через `kb_agent/utils/net_security.py` (`validate_public_url`, `safe_fetch_bytes`) с проверкой каждого редиректа, блокировкой приватных/loopback IP, `trust_env=False` и фиксацией проверенного IP (защита от DNS rebinding).
- **Недоверенный контент:** содержимое заметок для LLM и MCP оборачивается в `<untrusted_note>...</untrusted_note>` с экранированием атрибутов и нейтрализацией закрывающего тега; `PromptScanner` применяется к пользовательским данным, но не к `system`-промптам; при включённом LLM-judge сбой сканера закрывает запрос (fail-closed).
- **Human-in-the-loop:** в MCP нет инструмента подтверждения; pending-изменения применяются только человеком через CLI. При подтверждении/отклонении проверяются `payload_hash`, `revision` и срок действия.
- **Web UI:** привязка к loopback по умолчанию, Bearer-токен `KB_WEBUI_TOKEN` для не-loopback адресов, CSRF double-submit (токен только через заголовок/тело, не через query), заголовки безопасности с CSP nonce.
- **Пути к файлам:** чтение локальных файлов блокирует symlink-выходы за корень (`is_relative_to`); запись в vault/config — только атомарная (`mkstemp` + `fsync` + `os.replace`).
- **Транзакции SQLite:** многошаговые изменения выполняются в `BEGIN IMMEDIATE` с `SAVEPOINT` и потокобезопасным `RLock`; бэкап — только через `backup()` или после `PRAGMA wal_checkpoint(TRUNCATE)`.
- **Состояние в CI:** артефакт `kb-state.enc` шифруется ключом `KB_STATE_ENCRYPTION_KEY` (AES-256-CBC + PBKDF2, retention 7 дней); без ключа состояние не сохраняется.

Подробности — в [SECURITY.md](SECURITY.md) и [AGENTS.md](AGENTS.md).

## Архитектура

```text
kb_agent/
├── sources/      # коллекторы: telegram, youtube, rss, local_files, web, email, x
├── processing/   # pipeline/ (base, queue, digest, runner), llm_client/ (transport, policy, judge, summarize), privacy
├── storage/      # state (SQLite WAL + FTS5), repos/, proactive/ (settings, projects, insights), vault, pending, catalog, migrations
├── core/         # embeddings, vector_index, runtime_services, search, memory, digest, insights, proactive_insights/, graph, contradictions
├── agents/mcp/   # MCP-сервер: registry, resources, prompts, tools_*
├── cli/          # Typer CLI (kb-agent ...)
├── webui/        # FastAPI Web UI
└── utils/        # net_security, prompt_security, errors, logger, language, frontmatter, vector_math
```

**Стек:** Python 3.10+, SQLite + FTS5, Pydantic v2, Typer, Rich, httpx, MCP, PyYAML. Опциональные extras: `semantic`/`rerank` (sentence-transformers), `webui` (FastAPI), `telegram` (Telethon), `otel` (OpenTelemetry).

### Как работает конвейер

1. **Сбор** — новые посты, видео, RSS-записи, веб-страницы, письма и файлы попадают в `raw_queue`.
2. **Relevance Gate** — материал проверяется на соответствие целям и темам из профиля.
3. **Суммаризация** — LLM формирует структурированную заметку (JSON-схема `SummaryData`), тема валидируется по профилю; длинные тексты обрабатываются map-reduce.
4. **Запись** — заметка сохраняется в тематическую папку vault с YAML frontmatter.
5. **Индексация** — FTS5 + чанковые эмбеддинги; связи по общим тегам и авто-подсказки слияний (`pending`, только через `kb-agent confirm`).
6. **Каталог и дайджест** — обновляются `Catalog.md` и `Дайджест.md`; опционально scheduled-дайджест и проактивные инсайты.

### Проактивные инсайты и Web UI

- **5 триггеров** критической массы: `cluster_convergence`, `decision_contradiction`, `blind_spot_risk`, `cross_domain_bridge`, `gap_closure`; пороги, cooldown, дневной/недельный бюджет и адаптивная калибровка по реакциям.
- **Управление:** `kb-agent insights config/scan/list/ack`, `kb-agent projects list/add/pause/archive`; MCP-инструменты `kb_configure_proactive_insights`, `kb_pull_proactive_insights`, `kb_ack_insight`, `kb_upsert_project_context`.
- **Web UI:** `kb-agent webui` — страницы `/`, `/notes/{id}`, `/pending`, `/insights` и API `/api/graph`, `/api/insights`, `/api/pending`, `/api/notes/{id}/feedback`.
- **Синхронизация с Obsidian:** `kb-agent sync [--watch]` — сверка по mtime и SHA-256, политика конфликтов Human-First.

## Обратная связь и самоулучшение

```bash
kb-agent feedback rate <note_id> 5 --comment "Отличный конспект"
kb-agent feedback tell "Нужно больше примеров кода"
kb-agent feedback metrics
kb-agent self-improve                # метрики и предложения
kb-agent self-improve list --json
kb-agent self-improve apply-prompt <proposal_id> "текст промпта"
kb-agent self-improve rollback agent_prompt 1
```

Предложения хранятся в SQLite (`prompt_proposals`) и проходят путь `proposed → confirmed → applied/rejected/failed`. Применение промптов и конфигов проверяется на `tests/eval_set.json` и требует подтверждения; откат версий также подтверждается.

## Участие в разработке

- Сообщения об ошибках и идеи — через GitHub Issues.
- Pull Requests приветствуются; новые источники наследуют `BaseSource` из `kb_agent/sources/base.py`.
- Перед коммитом запускайте проверки из [AGENTS.md](AGENTS.md): `pytest -q --ignore=CodereviewKB`, `ruff check .`, `ruff format --check .`, `python scripts/check_mypy_baseline.py`, `scripts/check_prompts_sync.py`, `scripts/check_mcp_docs_sync.py`, `scripts/check_versions_sync.py`, `scripts/check_text_hygiene.py`.

Изменения — в [CHANGELOG.md](CHANGELOG.md).

## Лицензия

MIT — см. [LICENSE](LICENSE).

## Связанные проекты

- [Obsidian](https://obsidian.md) — хранение заметок (vault)
- [Model Context Protocol (MCP)](https://modelcontextprotocol.io) — стандарт интеграции ИИ-агентов
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — сбор метаданных и субтитров YouTube

## Поддержка

Если проект оказался полезен — поставьте звезду и поделитесь с коллегами.

*Сделано с вниманием к осознанной работе со знаниями.*
