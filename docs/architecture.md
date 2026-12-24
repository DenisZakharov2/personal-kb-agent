# Архитектура kb-agent (v0.7.x)

> Актуальное описание модульной архитектуры. Монолитные `state.py` и `mcp_server.py`
> разбиты на пакеты `kb_agent/storage/repos/*`, `kb_agent/agents/mcp/*`, `kb_agent/webui/*`.

## Общая схема

```mermaid
flowchart TD
    subgraph Sources["Источники данных (7 типов)"]
        TG[Telegram<br/>t.me/s/...]
        YT[YouTube<br/>yt-dlp]
        RSS[RSS]
        WB[Web]
        X[X]
        GM[Gmail]
        LF[local_files]
    end

    subgraph Collect["Сбор в raw_queue"]
    end

    subgraph Pipeline["Конвейер обработки"]
        RG[Relevance Gate]
        LLM[LLM суммаризация (структурированный JSON)]
    end

    subgraph Storage["Хранилище (storage/repos/*)"]
        Vault[Vault .md + YAML frontmatter]
        Notes[(notes / notes_fts FTS5)]
        Chunks[(note_chunks — точный RAG)]
        Memories[(agent_memories + namespace)]
        Links[(note_links / граф знаний)]
        Pending[(pending_changes)]
        Projects[(project_contexts / проактивные инсайты)]
    end

    subgraph Interfaces["Интерфейсы"]
        MCP[MCP сервер (stdio/HTTP) — ресурсы + инструменты]
        WEB[Web UI (FastAPI, Bearer+CSRF)]
        CLI[CLI (Typer)]
    end

    TG --> Collect
    YT --> Collect
    RSS --> Collect
    WB --> Collect
    X --> Collect
    GM --> Collect
    LF --> Collect
    Collect --> Pipeline
    Pipeline --> LLM
    LLM --> Storage
    Storage --> MCP
    Storage --> WEB
    Storage --> CLI
```

## Архитектура компонентов (слои)

| Слой | Модули | Ответственность |
|---|---|---|
| **Конфигурация** | `kb_agent/config.py`, `.env` | Переменные окружения, пути, профиль, онбординг (Pydantic v2) |
| **Источники** | `kb_agent/sources/registry.py`, `kb_agent/sources/manager.py`, `kb_agent/sources/{telegram,youtube,rss,web,x,gmail,local_files}.py`, `kb_agent/sources/url_fetch.py` | 7 типов источников; SQLite-таблица `sources` — источник истины; YAML — только import/export |
| **Сбор** | `kb_agent/processing/pipeline.py` | Конвейер: сбор → Relevance Gate → суммаризация → vault → FTS → каталог → дайджест |
| **LLM** | `kb_agent/processing/llm_client.py` | OpenAI-совместимый API, circuit breaker, повторы, потоковый режим, защита от prompt injection |
| **Хранение** | `kb_agent/storage/state.py` + `kb_agent/storage/repos/{notes,memory,proactive,...}.py`, `kb_agent/storage/vault.py`, `kb_agent/storage/pending.py`, `kb_agent/storage/catalog.py` | SQLite WAL + FTS5 + миграции (схема v39), атомарные транзакции (BEGIN IMMEDIATE + SAVEPOINT), заметки .md, pending, каталог |
| **Память** | `kb_agent/core/memory.py`, `kb_agent/storage/repos/memory.py` | Долгосрочная память agent_memories с namespace/agent_id, семантический rerank, кэш embedding_blob |
| **Эмбеддинги** | `kb_agent/core/embeddings.py` | E5-префиксы query:/passage:, note_chunks, semantic_search_chunks (смешанные размерности) |
| **Синхронизация vault** | `kb_agent/core/vault_sync.py` | Инкрементальный скан vault (mtime+SHA-256), игнор служебных папок (MOC, Архив, Digests, Graph) |
| **Поиск** | `kb_agent/core/search.py`, `kb_agent/core/graph.py` | FTS5 + гибридный поиск, граф знаний, сущности, противоречия |
| **Дайджест/MOC** | `kb_agent/core/digest.py` | Дайджесты за период, MOC, проактивные инсайты в дайджесте |
| **Проактивные инсайты** | `kb_agent/core/proactive_insights.py`, `kb_agent/storage/proactive.py` | Проактивные авто-инсайты по проектам, адаптивная калибровка порогов |
| **MCP** | `kb_agent/agents/mcp/{resources,tools_*,runtime,registry,server,prompts}.py` | Ресурсы `kb://*`, 3-уровневая модель инструментов, read-in-executor, HTTP-транспорт |
| **Web UI** | `kb_agent/webui/{app,security,routes_api,routes_ui}.py` | FastAPI, Bearer-токен, CSRF double-submit, CSP nonce, TrustedHost, include_private=False |
| **CLI** | `kb_agent/cli/{main,commands/*.py}` | Typer: process run/reindex/doctor/reconcile/backup/capture/confirm/sources/graph |

## Жизненный цикл данных (Pipeline)

1. `kb-agent process run` — сбор из всех включённых источников в `raw_queue`.
2. Relevance Gate проверяет каждый элемент; нерелевантные — `skipped`.
3. Релевантные суммаризируются LLM в структурированный JSON (`SummaryData`).
4. Запись в vault (.md с YAML frontmatter), индексация в `notes`/`notes_fts`, чанки в `note_chunks`, эмбеддинги.
5. Генерация `Каталог.md` и `Дайджест.md`; проактивное сканирование инсайтов.

## Хранение данных

- **Состояние** — SQLite `data/state.db` (WAL): `raw_queue`, `notes`, `notes_fts`, `note_chunks`, `note_links`, `agent_memories`, `memories_fts`, `feedback`, `prompt_history`, `processed`, `pending_changes`, `sources`, `vault_sync_state`, `project_contexts`, `proactive_insights`, `proactive_trigger_state`.
- **Конфигурация источников** — SQLite-таблица `sources` в `data/state.db` (каноническое хранилище). `data/sources.yaml` — только импорт/экспорт.
- **Профиль** — `data/user_profile.yaml` (секция `user`: темы, цели/active_goals/goal, интересы).
- **Заметки** — Markdown с YAML frontmatter в тематических папках vault; приватность `is_private`, архивация `is_archived`.
- **Промпты** — единый источник `kb_agent/resources/prompts/`; `config/prompts/` — пользовательские оверрайды; синхронизируются через `scripts/check_prompts_sync.py`.

## Интерфейсы

- **MCP** (`kb-agent mcp-serve`): ресурсы `kb://profile`, `kb://moc`, `kb://digests/latest`, `kb://insights/unread`, `kb://notes/{id}`, `kb://topics/{topic}`, `kb://sessions/{id}`, `kb://projects/{slug}/insights`; инструменты 3 уровней (read-only / direct write / human-confirmed pending writes).
- **Web UI** (`kb-agent webui`): FastAPI на loopback по умолчанию; Bearer-токен `KB_WEBUI_TOKEN`, CSRF double-submit, заголовки безопасности (CSP с nonce), `TrustedHostMiddleware`. Приватные заметки исключаются по умолчанию.
- **CLI** (`kb-agent`): `process run`, `process digest`, `reindex`, `doctor`, `reconcile`, `backup`, `capture`, `confirm`, `sources`, `graph deduplicate`.

## Безопасность

- **SSRF-защита:** внешние HTTP через `kb_agent/utils/net_security.py` (`safe_fetch_bytes` / `validate_public_url`, `trust_env=False`).
- **Приватность по умолчанию (`include_private=False`):** MCP-инструменты, граф, инсайты, дайджесты, MOC исключают приватные заметки/источники.
- **Prompt Injection:** недоверенный текст заметок оборачивается в `<untrusted_note>...</untrusted_note>`; `PromptScanner` только для `role != "system"`.
- **Безопасность провайдеров:** `is_local_provider` проверяет хост через `ipaddress.is_loopback`.
- **Транзакции SQLite:** `BEGIN IMMEDIATE` + `SAVEPOINT` для многошаговых изменений.

## Тестирование и качество

- **pytest** — unit и интеграционные тесты (в т.ч. `tests/test_v071_*.py`).
- **Ruff** — линтинг и форматирование.
- **mypy** — статическая типизация; baseline `0` ошибок (`scripts/check_mypy_baseline.py`).
- **check_prompts_sync.py** — синхронность `config/prompts` ↔ `kb_agent/resources/prompts`.
- **check_versions_sync.py** — синхронность версий pyproject ↔ SKILL.md ↔ CHANGELOG.md.
- **check_text_hygiene.py** — модзибак, инородные скрипты, смешанные слова, незакрытые ссылки.
- **pip-audit** — аудит зависимостей.
- **GitHub Actions CI** — `ci.yml` (единый набор проверок: lint, mypy, синхронизация промптов/MCP-доков/версий, text hygiene, тесты, сборка и установка wheel).
