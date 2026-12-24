# AGENTS.md — Инструкция для ИИ-агентов разработки

Этот файл описывает архитектуру, обязательные инварианты и команды проверки для AI-агентов (Claude Code, Cursor, Codex и др.), вносящих изменения в репозиторий `personal-kb-agent`.

## Карта архитектуры
- `kb_agent/sources/` — коллекторы источников (`telegram`, `youtube`, `rss`, `local_files`, `web`, `email`, `x`) и `registry.py` (импорт из Pocket/Obsidian/Notion реализован в `kb_agent/core/import_core.py`).
- `kb_agent/processing/` — `pipeline/` (`base`, `queue`, `digest`, `runner`, `client` — основной конвейер обработки), `llm_client/` (`models`, `ollama`, `judge`, `policy`, `transport`, `summarize`, `client` — вызов LLM, circuit breaker, retry, JSON extraction), `privacy.py` (маскировка PII, приватные теги/источники, `is_local_provider`).
- `kb_agent/storage/` — `state.py` (SQLite WAL + FTS5 + миграции схемы), `vault.py` (Markdown-заметки с YAML frontmatter, атомарная запись), `pending.py` (pending-подтверждения с `BEGIN IMMEDIATE` и `SAVEPOINT`), `catalog.py`, `proactive/` (`settings`, `projects`, `insights`, `repository`, `constants` — репозиторий проактивных инсайтов).
- `kb_agent/core/` — `embeddings.py` (E5-префиксы `query:` / `passage:`), `vector_index.py` (in-memory индекс `note_chunks`), `runtime_services.py` (кэш `EmbeddingEngine`/`Reranker`/`LLMClient`), `search.py`, `memory.py`, `digest.py`, `insights.py`, `proactive_insights/` (`triggers`, `budget`, `synthesizer`, `engine`, `types`), `graph.py`, `contradictions.py`, `import_core.py`, `self_improvement.py`, `metrics.py`.
- `kb_agent/config.py` — `AppConfig` с подконфигами `llm` (`LLMConfig`), `embedding` (`EmbeddingConfig`), `proactive` (`ProactiveConfig`), `privacy` (`PrivacyConfig`) и плоскими свойствами-делегатами для обратной совместимости.
- `kb_agent/agents/mcp_server.py` — точка входа MCP-сервера (stdio JSON-RPC), реэкспорт пакета `kb_agent.agents.mcp`; 3-уровневая модель прав инструментов.
- `kb_agent/cli/` — Typer CLI (`kb-agent ...`).
- `kb_agent/webui/` — интерактивный Web UI (`kb-agent webui`): Bearer-токен (`KB_WEBUI_TOKEN`), CSRF double-submit, заголовки безопасности (CSP с nonce); API (`/api/graph`, `/api/insights`, `/api/pending`, `/api/notes/{id}/feedback`) и HTML-страницы (`/`, `/notes/{id}`, `/pending`, `/insights`). Приватные заметки исключаются по умолчанию (`include_private=False`).
- `kb_agent/agents/mcp/` — пакет MCP-ресурсов и инструментов: `resources.py` (ресурсы `kb://profile`, `kb://moc`, `kb://digests/latest`, `kb://metrics`, `kb://insights/unread`, `kb://notes/{note_id}`, `kb://topics/{topic}`, `kb://sessions/{session_id}`, `kb://projects/{slug}/insights`), `tools_proactive.py`, `tools_memory.py`, `tools_agent_write.py`, `tools_context_pack.py`, `runtime.py` (`_Runtime` кэш), `registry.py`.
- `kb_agent/utils/` — `net_security.py` (SSRF-защита), `prompt_security.py` (PromptScanner), `errors.py` (единый контракт ошибок `error_code`/`retryable`/`hint`), `logger.py` (SecretFilter), `language.py`, `frontmatter.py`, `stemmer.py`.
- `config/prompts/` и `kb_agent/resources/prompts/` — зеркалируемые промпты (должны быть идентичны байт-в-байт).

## Обязательные команды проверки
Перед завершением любых изменений запустите:
```bash
pytest -q
ruff check .
python scripts/check_mypy_baseline.py
python scripts/check_prompts_sync.py
python scripts/check_versions_sync.py
python scripts/check_text_hygiene.py
```

## Ненарушимые инварианты безопасности и архитектуры
1. **SSRF-защита:** Любые внешние HTTP-запросы к пользовательским URL (`web`, `rss` и новые источники) должны идти через `kb_agent/utils/net_security.py` (`safe_fetch_bytes` / `validate_public_url`) с проверкой каждого редиректа и лимитом размера ответа.
2. **Приватность по умолчанию (`include_private=False`):** Все MCP-инструменты, граф, инсайты, дайджесты и MOC обязаны исключать приватные заметки и приватные источники (`llm.is_source_excluded(...)`), если пользователь явно не разрешил обратное в локальном CLI.
3. **Не санитизировать `system`-промпты:** `PromptScanner` применяется только к недоверенным данным (`user`-контент, сырые тексты, содержимое заметок). Сообщения с `role == "system"` никогда не проходят через `PromptScanner`.
4. **Оборачивание заметок для LLM:** Содержимое заметок, передаваемое в LLM или возвращаемое через MCP (`kb_get_note`), считается недоверенными данными (`<untrusted_note>...</untrusted_note>`).
5. **Безопасность провайдеров:** `is_local_provider(provider, base_url)` проверяет реальный хост `base_url` через `ipaddress.is_loopback`, а не только имя провайдера.
6. **Транзакции SQLite:** Многошаговые изменения состояния (`PendingManager.confirm_change`, активация версий промптов) выполняются в `BEGIN IMMEDIATE` с `SAVEPOINT` для атомарного отката. Бэкап SQLite выполняется только через `sqlite3.Connection.backup()` или после `PRAGMA wal_checkpoint(TRUNCATE)`.
7. **Синхронность промптов:** Единый источник дефолтных системных промптов — `kb_agent/resources/prompts/` (упаковано в пакет, проверяется `check_prompts_sync.py`). `config/prompts/` — только пользовательские оверрайды. При правке любого дефолтного промпта в `kb_agent/resources/prompts/` обязательно синхронизировать копию в `config/prompts/` (и наоборот — для оверрайдов) и проверять `python scripts/check_prompts_sync.py`.
8. **3-уровневая модель MCP-инструментов:**
   - *Read-only* (доступны сразу): `kb_search`, `kb_get_note`, `kb_get_insights`, `kb_sources_status`, `kb_list_proposals`, `kb_get_proposal`, `kb_recall`, `kb_context_pack`, `kb_semantic_search`, `kb_hybrid_search`, `kb_ask_with_sources`, `kb_get_entity`, `kb_graph_neighbors`, `kb_metrics`, `kb_pull_proactive_insights`.
   - *Direct write / vault generation* (пишут в память/граф/vault без `confirm`, но с rate limit и проверкой приватности): `kb_remember`, `kb_forget`, `kb_summarize_session`, `kb_detect_contradictions`, `kb_digest`, `kb_moc`, `kb_export_graph`, `kb_configure_proactive_insights`, `kb_ack_insight`, `kb_upsert_project_context`, `kb_draft_note`, `kb_ingest_url`, `kb_link_notes`.
   - *Human-confirmed pending writes* (создают `pending_changes`, применяются только человеком через `kb-agent confirm <id>`): `kb_add_source`, `kb_remove_source`, `kb_enable_source`, `kb_update_profile`, `kb_revert_prompt`, `kb_reject_proposal`, `kb_propose_merge`, `kb_append_to_note`.
9. **Безопасность путей:** При чтении локальных файлов запрещены symlink-выходы за корень (`is_relative_to`), а при записи в vault и config — только атомарная запись (`mkstemp` + `fsync` + `os.replace`) внутри разрешённых директорий.
