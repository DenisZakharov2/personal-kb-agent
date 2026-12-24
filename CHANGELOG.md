# Changelog

Все заметные изменения в этом проекте документируются в этом файле.

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.0.0/),
и проект следует [Semantic Versioning](https://semver.org/lang/ru/).

## [0.8.1] - 2026-12-24

### Безопасность и аудит v0.8.0 → v0.8.1
- **P1-1:** Единый helper `wrap_untrusted_text()` в `prompt_security.py` с экранированием `</untrusted_note>` и атрибутов; применён повсеместно (поиск, инсайты, память, проактивные инсайты).
- **P1-2:** LLM-as-judge переведён на fail-closed (явный ALLOW, пустой ответ = block), чанкование длинных текстов, thread-local флаг рекурсии, Lock на HTTP-клиент.
- **P1-3:** MCP Prompts возвращают `PromptMessage(role="user", ...)` вместо голого `TextContent`.
- **P1-4:** `include_private=False` в WebUI index, `is_source_excluded` в `kb_get_note`/`kb://notes/{note_id}`, дайджест фильтруется по приватности.
- **P1-5:** `revision` обязателен и валидируется (не bool) в `api_pending_reject` и двух смежных точках.
- **P1-6:** `external_id` включает нормализованные query-параметры (без utm_*/fbclid/gclid/si).
- **P1-7:** `SourceManager.run_collection()` добавляет ошибки сборщиков в `result.errors`, не трогает упавшие источники.
- **P1-8:** `LLMClient` потокобезопасен (`threading.local()` для judge, `Lock` на `_http_client`).
- **P1-9:** `claim_next`/`activate_prompt_version`/`save_note_chunks` через `db.transaction()`, `backup_to()` под `_lock`.
- **P2 (S1-S9, B1-B12):** маскировка секретов в логах (exc_info, Bearer, query), SSRF (redirect headers, IDN, пустой Location, localhost.), path containment в vault, гомоглифы в сканере, rate limiter после `get_spec`, `.strip()` на токене, `TrustedHostMiddleware` + security headers, allowlist для `local_files`, zip-bomb/PDF лимиты, Bearer не на локальный провайдер, валидация slug Telegram.
- **B3/B4:** транзакционность `save_note_chunks` и атомарность `archive_note`/`restore_note` с откатом `os.replace`.
- **B6/B7:** `split("/")` для `data-post` Telegram, `CHARSET None` и экранирование в IMAP.
- **B9:** `kb_pull_proactive_insights` default `mark_shown=False`.
- **P3:** `"model": ""` → `e.model`, `import_module("numpy")` кэширован, `configure_file_logging` один handler, ERROR_HINTS дополнены, `prompt_scanner` в `__all__`, `_MODEL_CACHE` очищается в `close()`, атомарный `.bak`, `_is_loopback_hostname` дедуплицирован, `auto_ollama_active` флаг, `is_loopback_host` `.strip().lower()`, Markdown экранирование в `/moc`, TOCTOU в `kb_draft_note`, `help` из docstring.

## [0.8.0] - 2026-12-24

### Декомпозиция P2-1 и двуязычная документация
- **AppConfig:** поля сгруппированы в подконфиги `llm` (`LLMConfig`), `embedding` (`EmbeddingConfig`), `proactive` (`ProactiveConfig`), `privacy` (`PrivacyConfig`); плоские имена (`config.openai_model` и др.) сохранены как свойства-делегаты, принимаются в конструкторе, `model_copy(update=...)` и прежних `KB_*` env-переменных.
- **`core/proactive_insights/`:** модуль разбит на пакет `types.py` (модели и чистые помощники), `triggers.py` (5 триггеров и загрузка данных), `budget.py` (порог/cooldown/бюджет), `synthesizer.py` (LLM-синтез и Novelty Gate), `engine.py` (оркестратор) с сохранением фасада `ProactiveInsightEngine` и приватных методов.
- **`storage/proactive/`:** модуль разбит на `constants.py`, `base.py`, `settings.py`, `projects.py`, `insights.py`, `repository.py` (фасад `ProactiveRepository` на mixin'ах) с сохранением всех импортов и поведения.
- **`processing/llm_client/`:** модуль разбит на `models.py`, `ollama.py`, `policy.py`, `judge.py`, `transport.py`, `summarize.py`, `client.py`; фасад сохраняет `LLMClient`, `LLMResponse`, `SummaryData`, `_extract_json_block`, `_split_for_summarize` и patch-совместимость `llm_client.httpx.Client`.
- **`processing/pipeline/`:** модуль разбит на `base.py`, `queue.py`, `digest.py`, `runner.py`, `client.py`; фасад сохраняет `Pipeline`, `run_digest` и patch-цели `run_collection`/`ensure_prompt_seeded`.
- **Документация:** полноценный двуязычный `README.md` / `README.en.md` с переключателем языка, архитектурой, MCP-моделью прав, контрактом ошибок, приватностью и самоулучшением; актуализированы `AGENTS.md` и `docs/architecture.md`.
- **T1:** тесты раскладки пакетов и подконфигов в `tests/test_v080_config.py`.

## [0.7.6] - 2026-12-24

### DX и производительность (дорожная карта v0.7.5)
- **RuntimeServices:** `kb_agent/core/runtime_services.py` — потокобезопасный кэш `EmbeddingEngine`, `Reranker` и `LLMClient` по отпечатку настроек с закрытием устаревших `httpx.Client`; используется в MCP (`_runtime`), `SearchEngine`, `Pipeline`, CLI и `SelfImprovementEngine`; `reset_runtime()` и тестовая фикстура закрывают кэш.
- **Единый контракт ошибок:** `kb_agent/utils/errors.py` (`error_code`, `message`, `retryable`, `hint`); MCP `ErrorOutput`/`_error_result` отдают новые поля и сохраняют legacy `code`; CLI JSON-ошибки (`error_payload`/`output_error`) добавляют `error_code`/`retryable`/`hint` и сохраняют legacy `error`; код `unavailable` для отсутствующих зависимостей.
- **Векторный индекс:** `kb_agent/core/vector_index.py` — in-memory снимок векторов `note_chunks` (готовая numpy-матрица float32 по размерностям, fallback через `array("f")`); инвалидация по `PRAGMA data_version`, `conn.total_changes` и stat файла БД/WAL; поиск остаётся точным kNN, фильтрация приватности/архива выполняется в памяти.
- **T1:** регрессионный сьют `tests/test_v076_fixes.py`.

## [0.7.5] - 2026-12-24

### Исправления P2/P3 из независимого аудита v0.7.3
- **P2-1 (часть):** `vector_math.py` перенесён в `kb_agent/utils/` — устранена инверсия слоёв `storage -> core` (в `core/vector_math.py` оставлен шим совместимости).
- **P2-2:** `SourceRegistry.load()` кэширует непустой реестр (с `force=True` для перезагрузки); `SourceConfig.extra` сохраняется в SQLite (миграция схемы v40).
- **P2-3:** `semantic_search_chunks` — один запрос `WHERE note_id IN (...)` вместо N+1; постоянный `httpx.Client` (keep-alive) в `LLMClient` и `EmbeddingEngine`; `importlib.import_module` вместо `__import__`.
- **P2-4:** async-роуты WebUI выносят SQLite-работу в `anyio.to_thread.run_sync`; CSRF проверяется до валидации параметров; `_form_or_json` возвращает 400 на битый JSON; path-сегменты экранируются через `quote(..., safe="")`; единая политика CSRF-cookie `samesite=lax`.
- **P2-5:** миграция прерывается при сбое бэкапа (флаг `allow_without_backup` / `KB_ALLOW_MIGRATION_WITHOUT_BACKUP`); SQL-шаги выполняются атомарно через `BEGIN IMMEDIATE ... COMMIT`.
- **P2-6:** `check_text_hygiene.py` ловит деванагари и смешанные слова вне inline-кода; исправлены 4 опечатки в `docs/architecture.md`.
- **P2-7:** тесты конфига изолированы через `tmp_path`; тест yt-dlp проверяет реальный `_validate_youtube_url`; удалены дублирующий `quality.yml` и неиспользуемый `setuptools_scm`.
- **P3:** circuit breaker `LLMClient` защищён `threading.Lock`; диагностические ошибки MCP переведены на английский; реальные каналы в примерах заменены на `example_tg_channel`/`example_channel`; `__import__` заменён на импорт.
- **T1:** регрессионный сьют `tests/test_v075_p2_p3_fixes.py`.

## [0.7.4] - 2026-12-24

### Исправления P0/P1 из независимого аудита v0.7.3
- **P0-1:** `validate_public_url` — проверка литеральных приватных/loopback IP вынесена из `except ValueError`; `UnsafeURLError` больше не проглатывается при `resolve_dns=False`.
- **P0-2:** `safe_fetch_bytes` — `httpx.Client(trust_env=False)` и IP-pinning проверенного адреса с сохранением `Host`/TLS SNI против DNS rebinding.
- **P1-1:** Auto-Ollama — убран принудительный `model=config.openai_model` в `proactive_insights.py` и `digest.py`.
- **P1-2:** кэширование `EmbeddingEngine` и `Reranker` в MCP-поиске и `SearchEngine`; `importlib.import_module` вместо `__import__`.
- **P1-3:** потокобезопасность `Database` (`threading.RLock`, вложенные `SAVEPOINT`, валидация имени savepoint), `mcp/resources.py::read_resource` через `_runtime.get_executor()`.
- **P1-4:** нормализация UTC-сравнений через SQLite `datetime(...)` в `storage/repos/queue.py`.
- **P1-5:** fail-closed при сбое `prompt_scanner` в `llm_client.py` и передача в LLM-judge уже отредактированных сообщений (`_prepare_messages`).
- **P1-6:** экранирование XML-атрибутов и нейтрализация `</untrusted_note>` в `agents/mcp/helpers.py`, унификация `tools_proactive.py`.
- **P1-7:** CSRF-токен только через заголовок/тело в Web UI API; оптимистичная блокировка `revision` в `PendingManager.reject_change` и `api_pending_reject`.
- **P1-8:** прямой проброс `UnsafeURLError` в `sources/url_fetch.py`; предупреждение о fallback-языке субтитров в `sources/youtube.py`.
- **P1-9:** синхронизация всех 36 MCP-инструментов в `SKILL.md`, `.cursorrules` (включая `x` в `kb_add_source`), актуализация `scripts/legacy/README.md`; новый CI-скрипт `scripts/check_mcp_docs_sync.py`; выровнены версии `actions/upload-artifact` (v7.0.2) и `actions/download-artifact` (v7.0.0) в `collect.yml`.
- **T1:** регрессионный сьют `tests/test_v074_p0_p1_regressions.py` на все P0/P1.

## [0.7.3] - 2026-12-24

### Исправления из независимого аудита (CodereviewKB/1.md, блоки R0/P0/P1/P2/L1/D1/T1)
- **R0-01:** бэкап SQLite только при реальной миграции (`0 < current_version < SCHEMA_VERSION`), не плодить `.bak.*.db` на актуальной/свежей БД.
- **R0-02:** `LIKE ... ESCAPE '\'` + экранирование `\`, `%`, `_`; нормализация пробелов/регистра в тегах в `repos/notes.py` и `repos/memory.py`.
- **R0-03:** `reindex`/`reconcile` пробрасывают `is_private`/`is_archived` в `index_note` (приватность не сбрасывается).
- **R0-04:** `update_memory_embedding` (update на месте, не дубль строк), `_final_score` удаляется во всех ветках `_rerank`.
- **R0-05:** `complete_stream` использует `yield from` (спан на всём стриме); `_probe_local_ollama_model` только loopback, без `/v1`, `trust_env=False`; реальный `base_url` вместо хардкода.
- **P0-03:** Web UI — оптимистичная ревизия в `approve` (409 при конфликте), `snooze_days` валидация 1..365 (422), закрытый `<h2>`, убран `testserver` из дефолта allowed_hosts, `host` из `run_webui` в TrustedHostMiddleware, `is_loopback_host`.
- **P0-05:** `kb_ingest_url` полноценное извлечение URL через общую `url_fetch.fetch_and_extract_url` (safe_fetch_bytes, профильные коллекторы), реальный `raw_hash`/`raw_text`, дедупликация по `norm_source_id`; `capture` — дедупликация по `norm_source_id`, не класть текст ошибки в `raw_queue`, единый `title` в `capture_text`, User-Agent с версией.
- **P0-06:** `semantic_search_chunks` — размерность из запроса, фильтрация блобов с warning; `embed_notes(force=...)` пересчёт при смене модели/отсутствии чанков.
- **P1-01:** `read_resource` в `run_in_executor`, `kb://moc` только в памяти (`include_private=False`), `is_loopback_host` в HTTP-транспорте MCP.
- **P1-02:** `namespace`/`agent_id`/`source_note_ids` в remember/recall; `best_chunk_text` в context_pack; приватность связанных заметок; `note_id` во frontmatter + реальный `content_hash` в `kb_draft_note`.
- **P1-03:** `title`/`goal` в `text_fields_changed` (`upsert_project` сбрасывает embedding_blob); ленивый пересчёт эмбеддинга проекта в MCP.
- **P1-04:** `"MOC"` в `SERVICE_DIRS`, `"Архив"` в `IGNORED_DIRS` vault_sync.
- **P1-05:** `PendingManager(state, config=config)`; `merged_into` обновляется в `--dry-run`.
- **P1-06:** Telethon `connect`/`is_user_authorized` в `try/finally`, `None` при неавторизации; `MOC_SYSTEM_PROMPT` анти-инъекция; `_load_profile_goals` fallback `active_goals`/`goal`.
- **P2-05:** исправлен двойной подсчёт `skipped`, сводка по всем 7 типам источников.
- **P2-06/P2-07:** `check_text_hygiene.py` в pre-commit и `ci.yml`; убрано дублирование между `ci.yml` и `quality.yml`.
- **L1-01/L1-02:** лингвистические исправления, скрипт `scripts/check_text_hygiene.py` (код 0).
- **D1:** `AGENTS.md`, `README.en.md`, `CONTRIBUTING.md`, `docs/architecture.md` актуализированы под v0.7.x.
- **T1:** регрессионные тесты `tests/test_v071_*.py`.

## [0.7.2] - 2026-12-23

### Исправления из аудита v0.7.1 (блоки 1–5)
- **Тесты:** `tests/test_v071_proactive_fixes.py` и `tests/test_v071_webui_fixes.py` — регрессионные тесты на `_embed_text_blob` (embedding/vector/res), `_load_note_entities_map` (JOIN e.id + aliases), `_maybe_seed_from_profile` (user.goal), `upsert_project` (None/[]/сброс embedding_blob), `ack_insight(include_private=False)`, приватность `/api/graph`, формы CSRF+revision, `note_page` без `&lt;br&gt;`, CSP nonce, `is_loopback_host("0.0.0.0") is False`.
- **CI:** `check_versions_sync.py` добавлен в `ci.yml` и `quality.yml`; `sync-check` проверяет все 10 промптов.
- **P2-9:** `datetime(created_at)` вместо строкового сравнения дат в `proactive.py`.
- **L1:** лингвистические исправления (карта «проект–сущность», кодирует текст, existen → существуют, graza → графа, и back → и обратно, Дата digest, многшаговых, Найдённые, код-фесами, на_confirm, sources-page, со состоянием, базы знаний ТГК, письмо или закладку); CHANGELOG v0.4.1; `youtube-transcripts.md`; синхронизация `summarize_prompt.md` config↔resources.
- **D1:** `AGENTS.md` (Web UI интерактивный, новые MCP-инструменты v0.7.0), `SECURITY.md` (версия 0.7.x), `README.md` (`capture url` → `capture`, имя MCP-сервера `kb-agent`), `.cursorignore`.

## [0.7.0] - 2026-12-22

### Проактивные авто-инсайты (Proactive Insight Engine)
- **Схема БД v39:** добавлены таблицы `proactive_settings`, `project_contexts`
  (с `chosen_approach_json` и `known_risks_json`), `proactive_insights` и
  `proactive_trigger_state` с атомарной миграцией `BEGIN IMMEDIATE` + `SAVEPOINT`.
- **Движок `ProactiveInsightEngine` (`kb_agent/core/proactive_insights.py`):**
  5 триггеров критической массы (`cluster_convergence`, `decision_contradiction`,
  `blind_spot_risk`, `cross_domain_bridge`, `gap_closure`), `Novelty Gate`,
  `evidence_fingerprint`, дневной/недельный бюджет, cooldown и адаптивная калибровка.
- **Промпты и интеграции:** добавлены `proactive_insight_prompt.md` / `_en.md`,
  интеграция в `process run`, секция в `digest.py`, CLI `insights config/scan/list/ack`,
  `projects list/add/pause/archive` и шаг онбординга в `interview init`.
- **MCP и Web UI:** ресурсы `kb://insights/unread` и `kb://projects/{slug}/insights`,
  инструменты `kb_configure_proactive_insights`, `kb_pull_proactive_insights`,
  `kb_ack_insight`, `kb_upsert_project_context`, Web UI эндпоинты с `verify_csrf_token`
  и карточка `/insights`.

## [0.6.0] - 2026-12-22

### Second Brain 2.0 для человека (Трек D)
- **D1:** Двусторонняя синхронизация с Obsidian Vault (`kb-agent sync [--watch]`)
  — сканирование mtime + SHA-256, таблица vault_sync_state, обновление
  notes/notes_fts/note_links (manual), note_chunks, архивация удалённых файлов,
  политика конфликтов Human-First (agent-update.md)
- **D2:** Интерактивный Web UI (пакет kb_agent/webui/)
  — API: /api/pending, approve/reject, /api/notes/{id}/feedback, /api/graph,
    /api/stats/llm
  — HTML: главная, страница заметки с виджетом оценки 1-5, pending
  — Безопасность: Bearer-токен, CSRF double-submit, CSP/X-Frame-Options/
    X-Content-Type-Options, loopback-only
- **D3:** Entity Resolution — таблица entity_aliases, нормализация имён
  сущностей, команда `kb-agent graph deduplicate`
- **D4:** Быстрый захват — `kb-agent capture <цель> [--now] [--topic]`
  для URL (SSRF защита), локальных файлов и текста
- **D5:** Целевые брифинги (goals из профиля в дайджест) и
  экспорт карточек повторения (`kb-agent flashcards export --format anki|markdown`)

## [0.5.5] - 2026-12-22

### MCP 2.0 / Agent-First (Трек C)
- **C1:** 7 нативных MCP Resources (kb://profile, kb://moc, kb://digests/latest,
  kb://metrics, kb://notes/{id}, kb://topics/{topic}, kb://sessions/{id})
  с проверкой приватности и обёрткой <untrusted_note>
- **C2:** 4 встроенных MCP Prompts (kb_brief, kb_compare_positions,
  kb_find_gaps, kb_literature_review) на RU/EN
- **C3:** kb_context_pack — агрегированный контекст за 1 MCP-вызов с
  бюджетом токенов, дедупликацией и защитой от приватных данных
- **C4:** Инструменты агентской записи (kb_draft_note, kb_append_to_note,
  kb_link_notes, kb_ingest_url) с path-traversal и SSRF защитой
- **C5:** Миграция v35 — namespace, agent_id, source_note_ids в
  agent_memories для изоляции памяти между агентами

## [0.5.0] - 2026-12-22

### Модульное ядро (Modular Core)
- **B1:** `kb_agent/storage/state.py` разбит на доменные репозитории `kb_agent/storage/repos/*` (queue, notes, embeddings, graph, memory, prompts, meta) с тонким фасадом `StateManager` для обратной совместимости
- **B2:** `kb_agent/agents/mcp_server.py` разбит на пакет `kb_agent/agents/mcp/*` с декларативным реестром `@register_tool`, `runtime.py`, `registry.py`, `server.py`
- **B3:** Быстрый векторный поиск — эмбеддинги как BLOB (float32), двухфазная загрузка, таблица `note_chunks` с чанкингом, кэш эмбеддингов памяти (`agent_memories.embedding_blob`)
- **B4:** `kb_agent/resources/prompts/` — единственный источник дефолтных промптов; `config/prompts/` — опциональные оверрайды; `cli/commands/p3.py` разбит на `digest.py`, `graph.py`, `metrics.py`

### Гигиена репозитория (Chore)
- Удалены артефакты код-ревью `CodereviewKB/` из git-дерева, архивированы в `docs/archive/` (HYG-01/A2)
- Исправлены регрессии ruff (42 ошибки) и mypy (11 ошибок) после рефакторинга B1–B3

## [0.4.1] - 2026-12-21

### Безопасность (Security)
- **SSRF:** источник `X` теперь маршрутизируется через `kb_agent.utils.net_security.safe_fetch_bytes` с проверкой редиректов и лимитом размера ответа (`kb_agent/sources/x.py`)

### Производительность (Performance)
- **semantic_search:** двухфазная загрузка — сначала только `embedding_blob`, затем `content` по отобранным `note_id`; E5-префиксы `query:`/`passage:` (`kb_agent/core/memory.py`, `kb_agent/storage/state.py`)

### Конкурентность (Concurrency)
- **MCP-сервер:** синхронные обработчики обёрнуты в `asyncio.to_thread()` с защитой доступа к SQLite (`kb_agent/agents/mcp_server.py`)

### Гигиена репозитория (Chore)
- Удалены артефакты код-ревью `CodereviewKB/` из git-дерева (HYG-01)
- Версии синхронизированы в `pyproject.toml`, `SKILL.md`, `CHANGELOG.md`; добавлен `scripts/check_versions_sync.py` (HYG-02)
- Убраны внутренние метки Этап/Stage/P2/P3 из промптов и CLI; `pocket` → `x` (A3, LING-01)
- Добавлены регрессионные тесты v0.4.1 (`tests/test_v041_strategy_fixes.py`)

## [0.4.0] - 2026-12-18

### Безопасность (Security)
- **SSRF-защита:** добавлен `kb_agent.utils.net_security` (`safe_fetch_bytes`, `validate_public_url`) с проверкой DNS, `ipaddress.is_global`, ручной проверкой каждого редиректа и лимитом 10 МБ для `web`, `rss` источников
- **Symlink escape:** `local_files.py` запрещает выход за корень через симлинки (`resolve().is_relative_to()`), лимит 20 МБ на файл
- **Privacy bypass:** `is_local_provider` теперь проверяет реальный хост `base_url` через `ipaddress.is_loopback`, закрыт обход `KB_LOCAL_PROCESSING_MODE`
- **Redactor:** расширен для современных токенов (`sk-proj-`, `sk-ant-`, `sk-or-v1-`, `AKIA`, `AIza`, Telegram bot tokens, PEM-ключи)
- **WebUI:** `TrustedHostMiddleware` (loopback only), Bearer-токен `KB_WEBUI_TOKEN` для non-loopback, security headers (CSP, X-Frame-Options, X-Content-Type-Options), URL-кодирование `note_id`
- **Secrets в конфиге:** все credential-поля переведены на `pydantic.SecretStr` (скрыты в `repr`/`model_dump`)
- **Path traversal:** защита `get_prompt_path`, `vault.py`, `self_improvement.py` через `resolved.is_relative_to(base.resolve())`

### Исправления (Bug Fixes)
- **MCP:** `kb_get_note` возвращает корректный `tuple` вместо `list`, зарегистрирован `kb_reject_proposal` в `_LIST_TOOLS`
- **Приватность:** закрыты 6 утечек `is_private=1` через `kb_get_entity`, `kb_graph_neighbors`, `kb_export_graph`, `kb_get_insights`, `kb_digest`, `kb_moc`, `kb_propose_merge`
- **SQLite:** `pending_changes` — SAVEPOINT для атомарного отката при ошибке `_apply_change`, исправлен crash `no such column: updated_at` при просроченных заявках
- **FTS5:** `rebuild_fts(None)` перестраивает из `notes` вместо очищенного `notes_fts`
- **LLM Client:** `PromptScanner` не санитизирует `system`-промпты, сохраняет регистр, добавляет `topics_hint` всегда, Circuit Breaker half-open recovery
- **E5 Embeddings:** добавлены обязательные префиксы `"query: "` / `"passage: "` для `intfloat/multilingual-e5-small`
- **CoreImporter:** импортированные файлы помечаются `state='processed'`
- **Pending-очередь:** `_apply_failed` сохраняет конкретную ошибку в `result`, тесты и CLI читают причину
- **YouTube:** валидация `video_id` (`^[A-Za-z0-9_-]{6,32}$`), `lang` (`^[A-Za-z0-9_-]{2,16}$`), `--` перед URL в `yt-dlp`
- **Email:** IMAP UID вместо sequence numbers, `timeout=30`, защита от CRLF-инъекции в имени папки
- **RSS:** сбор через `safe_fetch_bytes` (SSRF-safe), мокируемая в тестах
- **Mypy baseline:** 0 ошибок (исправлены `email.py`, `mcp_server.py` типы)

### Документация и DX
- Добавлен `AGENTS.md` с картой архитектуры, командами проверки и инвариантами безопасности
- Синхронизированы `.cursorrules` и `SKILL.md` с реальным списком MCP-инструментов и 3-уровневой моделью прав
- Синхронизированы промпты `config/prompts/` ↔ `kb_agent/resources/prompts/` (суммаризация, дайджест, ответ с источниками)

### CI/CD
- `sync_sources_with_env.py` ограничен типами `telegram`/`youtube`
- `find_previous_state_run.sh` фильтрует `conclusion == "success"` и `expired == false`
- `collect.yml`: `PRAGMA wal_checkpoint(TRUNCATE)` перед `tar` для консистентного бэкапа
- `check_mypy_baseline.py` игнорирует комментарии в baseline файле

## [0.3.0] - 2026-12-09

### Добавлено
- RSS/Atom-источник (`sources/rss.py`) + зависимость `feedparser`
- Источник локальных файлов (`sources/local_files.py`) для `.md`/`.txt`/`.markdown`/`.pdf`/`.docx`
  (PDF — PyMuPDF, DOCX — python-docx), с игнором служебных каталогов и watch-режимом
- Долговременная память агента: таблица `agent_memories`, MCP-инструменты `kb_remember` / `kb_recall` / `kb_forget`
- Rate limiter в MCP-сервере (защита от DoS)
- Усиленная защита от prompt injection (нормализация текста + русские паттерны)
- Валидация URL для YouTube-источников
- **Daily/Weekly Digest и MOC:** `kb-agent digest [--period daily|weekly|all]` и `kb-agent moc`
  (vault/Digests/, vault/MOC.md), MCP-инструменты `kb_digest` / `kb_moc`
- **Semantic/Hybrid Search:** таблица `note_embeddings`, `kb-agent reindex-embeddings`,
  MCP-инструменты `kb_semantic_search` / `kb_hybrid_search`; модель
  `intfloat/multilingual-e5-small` через extra `semantic` (sentence-transformers)
- **Полировка:** авто-подсказки слияний в pipeline (после индексации похожих заметок — pending `merge_notes` без дублей, применение только через `kb-agent confirm`), английский `agent_prompt_en` (файл в обоих каталогах промптов + сидинг в `prompt_history`, выбор для EN-вопросов в поиске до активного RU-промпта), read-only MCP-инструмент `kb_metrics` (снимок `get_metrics` в `structuredContent`), scheduled-дайджест в конце `process run` (`KB_DIGEST_ENABLED`/`KB_DIGEST_SCHEDULE`, дайджест за сегодня не дублируется, ошибки не роняют конвейер)
- **Optional-задачи внутри пунктов:** LLM-as-judge второй проверки prompt injection
  (`KB_LLM_JUDGE_ENABLED`, fail-open при недоступности judge), map-reduce суммаризация
  длинных источников (>12000 символов: части → синтез, fallback — слияние без LLM),
  авто-суммаризация сессий агента по порогу новых фактов в pipeline и `kb-agent summarize-sessions`
  (миграция 32, `summarized_count`), многострочные значения в парсере `.env`
- **Optional-добивка roadmap:** pending-слияния заметок (`merge_notes`, миграция 31; CLI
  `update suggest-merges --pending`, MCP `kb_propose_merge`), EN-промпты суммаризации/ответов/
  дайджеста с выбором по языку источника, русский стемминг поисковых запросов (FTS5 prefix),
  embedding-boost в Relevance Gate, cross-encoder reranker (`kb_hybrid_search` с `rerank=true`),
  источники Email (IMAP) и X (syndication), локальный Web UI (`kb-agent webui`, extra `webui`),
  метрики (`kb-agent metrics`), JSON-логи (`KB_LOG_JSON=true`), опциональный OpenTelemetry-span
  LLM-вызовов (extra `otel`), Telethon-fallback сбора Telegram, `kb-agent watch-local`,
  переимпорт изменившихся локальных файлов и пользовательские расширения local_files
- **P4 — поиск, дайджест/MOC и память 2.0:** alpha-гибрид (`score = alpha·fts + (1−alpha)·cosine`),
  провайдеры embeddings ollama/openai/custom + `KB_EMBEDDING_*`, авто-эмбеддинг заметок в конвейере,
  MCP `kb_ask_with_sources`; таблица `digests` и история, `kb-agent digest --output vault|stdout|telegram`,
  per-topic MOC (`kb-agent moc --topic/--all` -> `vault/MOC/<тема>.md`), отдельный `digest_prompt.md`,
  детерминированный fallback дайджеста/MOC без LLM; `MemoryEngine` (семантический переранжирующий recall,
  приоритет текущей сессии), таблица `agent_sessions`, `kb_summarize_session`, `kb-agent cleanup-memories`
- **P3 — качество знаний и UX:** детектор противоречий (`kb-agent detect-contradictions`,
  связи `contradicts` в `note_links`, MCP `kb_detect_contradictions`), feedback-weighted
  retrieval в поиске, smart templates заметок по типам источников (`config/templates/`),
  экспорт графа знаний (`kb-agent export-graph`, MCP `kb_export_graph`), инструменты
  `kb_get_entity` / `kb_graph_neighbors`, `kb-agent ask --stream/--with-sources` с
  обязательными цитатами `[[note_id]]`, определение языка источника при суммаризации
- **Структурированные факты в суммаризации:** `SummaryData.entities`, `key_claims`,
  `confidence` (валидация 0.0–1.0); сохраняются в таблицы `entities`/`note_entities`,
  колонки `notes.key_claims/confidence`, frontmatter заметки и выдачу поиска/MCP
- Структурированный вывод MCP: `kb_semantic_search` / `kb_hybrid_search` возвращают
  SearchOutput с полем `relevance_reason`, `kb_recall` дополнен JSON-блоком фактов

### Исправлено
- Корректная передача параметров в `StateManager.recall_memories` (ранее возможны ошибки SQL)
- Миграция `published_at` в `raw_queue` для RSS
- Приватность семантического поиска: `kb_semantic_search` / `kb_hybrid_search` больше
  не выдают приватные заметки внешнему агенту (`include_private=False`, как в `kb_search`)
- Миграция источников: снят устаревший CHECK `source_type IN ('telegram','youtube')` —
  источники rss/local_files/web и плагинов теперь корректно добавляются в SQLite
- Web-источник (`sources/web.py`): основной текст страницы по URL (httpx + BeautifulSoup);
  без API-ключа LLM клиент автоматически переключается на локальный Ollama, если он доступен
  (отключается `KB_DISABLE_AUTO_OLLAMA=1`); Telegram-сбор с экспоненциальным backoff

### Изменено
- Документация (README, SKILL.md) обновлена под новые источники и инструменты памяти
- README.en.md синхронизирован с русской версией; исторический долг mypy полностью погашен (baseline 54 → 0, все ошибки типов исправлены без изменения поведения)

## [0.2.3] - 2026-11-16

### Исправлено
- **Приватность в CI:** состояние базы (vault + `state.db`) больше не публикуется открытым текстом
  в артефактах GitHub Actions — архив шифруется (`openssl aes-256-cbc -pbkdf2`) ключом из секрета
  `KB_STATE_ENCRYPTION_KEY`; без секрета состояние не сохраняется вовсе. Задан явный срок хранения
  артефакта (7 дней)
- **Секреты в CI:** секреты передаются через `env:` конкретного шага вместо `GITHUB_ENV`
  (больше не становятся постоянными переменными окружения для всех последующих шагов)
- **Пустые секреты в CI:** пустая переменная окружения больше не перекрывает значение по умолчанию
  (`load_config` трактует пустое значение как «не задано»)
- **`KB_LOCAL_PROCESSING_MODE` и redaction реально работают:** в локальном режиме запросы к внешнему
  LLM блокируются (раньше настройка только читалась); `KB_REDACT_FIELDS` вырезает чувствительные
  значения из запроса; `KB_REDACT_SOURCES` исключает контент источников из суммаризации и из
  контекста LLM-ответа. Добавлены поведенческие тесты
- **Двойной инкремент `attempts`:** счётчик попыток ведётся только в `claim_next`, из-за чего
  экспоненциальный backoff рос вдвое быстрее задуманного (1, 2, 4, 8 … минут)
- **Утечка соединений в MCP:** `StateManager`/`LLMClient` кэшируются на уровне процесса и
  закрываются при завершении сервера (раньше новое соединение создавалось на каждый вызов
  инструмента и никогда не закрывалось)
- **Контракт `kb_search`:** `maximum` лимита в JSON-схеме приведён к фактическому (20),
  а `total` теперь считается честным `COUNT` по FTS (добавлены поля `returned` и `has_more`)
- **Поиск дублей:** добавлена детерминированная сортировка и строгий критерий (общие теги **и**
  схожесть заголовков) — раньше одинаковые теги давали много ложных срабатываний
- **Фильтр спама в Telegram:** маркеры проверяются по границам слова («купить» больше не считается
  «купи», но «скидки»/«розыгрыши» распознаются по основе), причина пропуска сохраняется
  в `skipped_reason`, а отфильтрованный пост можно вернуть через `kb-agent retry <id>`
- **Предохранитель в конвейере:** при недоступном LLM очередь больше не «сгорает» целиком — после
  трёх подряд неудач обработка останавливается, а при открытом circuit breaker `LLMClient`
  текущий элемент возвращается в `new` без роста backoff, остальные остаются в `new`
- **`PROJECT_ROOT`:** корень проекта определяется по расположению `__file__`, а не по наличию
  чужого `pyproject.toml` в текущей директории
- **Мелкие правки:** корректное сообщение об отсутствии `yt-dlp` (extra `youtube` не существует),
  устойчивое извлечение JSON из ответа LLM, `yaml.safe_dump` вместо `yaml.dump`, явные скобки в
  `_make_snippet`, исправлены опечатки и артефакты генерации в комментариях

### Добавлено
- Модуль `kb_agent/processing/privacy.py` — политика приватности (локальный режим, redaction полей
  и источников) с набором тестов
- Функция `detect_spam()` в `kb_agent/utils/spam.py` — единый антиспам-фильтр возвращает причину
  срабатывания (пишется в `skipped_reason` очереди)
- Блокирующая проверка типов: `scripts/check_mypy_baseline.py` + `ci/mypy-baseline.txt`
  (CI падает при росте числа ошибок mypy; текущий долг снижен со 119 до 54 ошибок)
- Блокирующий `pip-audit` в CI (раньше проверка была декоративной из-за `|| true`).
  Аудит выполняется в изолированном окружении с зависимостями проекта
  (`scripts/audit_dependencies.sh`): предустановленные инструменты образа runner'а
  (пиновые `pip`/`setuptools`) не относятся к проекту и давали ложные срабатывания
- Исправлена уязвимая версия pytest в dev-зависимостях: `pytest>=8.0,<9` →
  `pytest>=9.0.3,<10` (PYSEC-2026-1845); версия согласована с `uv.lock`,
  рассинхрон которого появился в коммите `41e73ae`
- Проверка синхронности промптов `config/prompts` ↔ `kb_agent/resources/prompts`
  (`scripts/check_prompts_sync.py`)
- Все GitHub Actions закреплены по SHA; у всех workflow добавлен минимальный `permissions: contents: read`
- **Исправлен битый SHA в `KB Collect`:** для `actions/download-artifact` был указан SHA от
  `actions/upload-artifact` — workflow падал на шаге «Set up job» 6 дней подряд (11–15.11.2026)

### Изменено
- `AppConfig` предоставляет готовые пути (`db_file`, `profile_file`, `sources_file`, `log_file`,
  `vault_dir`) — меньше `Path | None` в коде и в проверках типов
- Отчёты аудита перенесены из корня репозитория в `docs/audits/`

## [0.2.2] - 2026-11-07

### Исправлено
- `rebuild_fts()` и `index_note()` теперь корректно хранят и индексируют текст заметки (`content`) в таблице `notes` — добавлена миграция шага 24 (`ALTER TABLE notes ADD COLUMN content`)
- `PROJECT_ROOT` в `config.py` теперь ищет корень репозитория через `pyproject.toml` вместо жёсткого `parent.parent` — исправлены тесты в CI (поиск упакованных промптов, `sources.example.yaml`, `eval_set.json`)
- Тест `test_kb_data_dir_moves_unset_paths` теперь задаёт `KB_VAULT_PATH`/`KB_LOG_PATH` через `monkeypatch` вместо зависимости от `.env`

## [0.2.1] - 2026-11-07

### Исправлено
- `rebuild_fts()` теперь индексирует текст заметки (`content`), а не её хеш (`content_hash`) — полнотекстовый поиск работает после перестроения индекса
- Команда `kb-agent import` зарегистрирована корректно (убрано несуществующее обращение к `Typer.registered_commands`)
- Японские символы в комментарии `kb_agent/utils/logger.py` заменены на русские
- Опечатка `conтенте` в системном промпте LLM (`kb_agent/processing/llm_client.py`) исправлена на `контенте`
- Убран мертвый тернарный оператор в `kb_agent/sources/registry.py` для YouTube-источников
- Описание CLI команды `main` приведено к понятному виду

## [0.2.0] - 2026-11-06

### Добавлено
- MCP-сервер с 12 инструментами (read + write через pending-подтверждение)
- Система версионирования промптов с откатом (self-improve)
- Обратная связь и метрики качества (feedback rate/tell/metrics)
- Режим локальной обработки (KB_LOCAL_PROCESSING_MODE)
- Редакция чувствительных полей/источников (KB_REDACT_FIELDS, KB_REDACT_SOURCES)
- Автоматическая генерация Каталог.md и Дайджест.md
- Полнотекстовый поиск через SQLite FTS5
- Сбор из Telegram и YouTube с дедупликацией
- Relevance Gate на основе пользовательского профиля
- Система миграций БД (schema_version)
- 297 тестов (pytest)

### Изменено
- Исправлена логика untrusted_content в MCP (внешний контент = untrusted)
- Исправлен CI workflow для автоматического сбора (восстановление state.db)
- Исправлены ошибки YouTube-сборщика (языки субтитров, raw_hash, mark_processed)
- Добавлена проверка TTL (expires_at) при подтверждении pending-изменений
- Исправлен приоритет загрузки .env файлов
- Исправлено несовпадение заголовков между Vault и SQLite FTS5
- Исправлен расчет score из FTS5 rank
- Расширен список стоп-слов для RelevanceGate
- Добавлена CI-проверка синхронизации config/ и kb_agent/resources/
- Исправлена разметка Markdown в README.md
- Добавлены недостающие переменные в .env.example
- yt-dlp перенесен в основные зависимости, убрана верхняя граница версии
- Удалена зависимость requests (заменена на httpx)
- Очищен корень репозитория (проектные черновики → docs/history/)
- Настроены GitHub Topics из keywords pyproject.toml

### Исправлено
- Подавление ошибок сборщиков (теперь пробрасываются для корректного exit code)
- Сбор старых постов вместо новых в Telegram
- Баги в генераторе каталога и VaultManager (None-safety, utf-8, atomic writes)
- Ложные срабатывания RelevanceGate из-за неполных стоп-слов
- Несовпадение типов промптов между prompts.py и search.py

## [0.1.0] - 2026-10-01

### Добавлено
- Базовая архитектура (CLI, Core, Processing, Sources, Storage, Agents)
- Интервью для создания пользовательского профиля
- SQLite схема с FTS5 индексом
- Базовый конвейер сбора и суммаризации
- Команды CLI: ask, search, insights, sources, process, interview
- Конфигурация через Pydantic v2 + .env
- Базовые тесты

---

### Типы изменений
- **Добавлено** — для новых функций
- **Изменено** — для изменений в существующей функциональности
- **Устарело** — для функций, которые скоро будут удалены
- **Удалено** — для удаленных функций
- **Исправлено** — для исправлений багов
- **Безопасность** — для уязвимостей