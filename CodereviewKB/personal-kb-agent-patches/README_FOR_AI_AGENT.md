# Инструкция для AI-агента: применение серии патчей `personal-kb-agent`

Этот архив содержит **7 атомарных, последовательных git-патчей** для репозитория `personal-kb-agent` (версия `v0.3.0`), устраняющих критические уязвимости безопасности, архитектурные дефекты, утечки приватных данных, ошибки SQLite/FTS5/Vault/LLM/MCP/CLI, рассинхронизацию промптов, проблемы CI-скриптов и документацию для агентов.

Полный отчёт аудита приложен в `CODEREVIEW_REPORT.md`.

---

## Содержимое архива

```text
.
├── README_FOR_AI_AGENT.md            # Эта инструкция
├── CODEREVIEW_REPORT.md              # Полный отчёт code review
└── patches/
    ├── 0001-fix-security-SSRF-guard-symlink-protection-privacy-b.patch
    ├── 0002-fix-llm-preserve-system-prompts-in-PromptScanner-fix.patch
    ├── 0003-fix-storage-pending-SAVEPOINT-expired-crash-rebuild_.patch
    ├── 0004-fix-mcp-fix-kb_get_note-tuple-close-6-privacy-leaks-.patch
    ├── 0005-fix-core-cli-E5-prefixes-allowlist-hardening-WAL-bac.patch
    ├── 0006-fix-prompts-ci-docs-sync-summarize-answer-prompts-fi.patch
    └── 0007-docs-agents-add-AGENTS.md-and-sync-.cursorrules-and-.patch
```

---

## Состав патчей (применять строго по порядку 0001 → 0007)

| № | Файл патча | Уровень риска | Что исправляет |
|---|---|---|---|
| 1 | `0001-fix-security-SSRF-guard-symlink-protection-privacy-b.patch` | **Critical / Security** | Добавляет `kb_agent/utils/net_security.py` (SSRF-проверка DNS + `ipaddress.is_global`, ручная проверка каждого редиректа, лимит 10 МБ); защищает `web.py`, `rss.py`, `local_files.py` (запрет symlink-выхода за корень, лимит 20 МБ), `youtube.py` (`--` перед URL, валидация ID/языка), `email.py` (защита от CRLF-инъекции IMAP, `timeout=30`, UID вместо sequence numbers); закрывает обход `is_local_provider` и расширяет `Redactor` в `privacy.py`; защищает `config.py` от path traversal в `get_prompt_path` и скрывает секреты из `repr`; укрепляет `webui/app.py` (Bearer-токен `KB_WEBUI_TOKEN` для non-loopback, `TrustedHostMiddleware`, security headers, `quote(note_id)`). |
| 2 | `0002-fix-llm-preserve-system-prompts-in-PromptScanner-fix.patch` | **Critical / LLM & Logs** | `PromptScanner` больше не ломает регистр, не даёт ложных срабатываний на обычные русские слова и очищает скрытые Unicode-символы (`Cf`/`Mn`/tag-блок); `llm_client.py` пропускает `role == "system"` при сканировании, всегда добавляет `topics_hint`, убирает квадратичную амплификацию ретраев, переиспользует `httpx.Client`, учитывает `Retry-After`, не триггерит circuit breaker на 4xx, исправляет `KB_DISABLE_AUTO_OLLAMA=0` и `raw_decode()`; `SecretFilter` в `logger.py` больше не падает на `%d`/`dict`-аргументах и маскирует современные ключи (`sk-proj`, `sk-ant`, `sk-or-v1`, `AKIA`, `AIza`). |
| 3 | `0003-fix-storage-pending-SAVEPOINT-expired-crash-rebuild_.patch` | **Critical / Data Integrity** | Устраняет падение `no such column: updated_at` при просроченном pending-запросе в `pending.py` и оборачивает `_apply_change()` в `SAVEPOINT`; добавляет миграцию 33 с 7 вторичными индексами в `state.py`, чинит `claim_next()`, `rebuild_fts(None)`, формат `expires_at` в `agent_memories`, батчинг `get_feedback_averages()`, добавляет `include_private=False` в `get_notes_by_entity()`; переводит `vault.py` на `mkstemp` + `fsync`, убирает $O(N)$ сканирование на новых заметках, добавляет CRLF-безопасный `_split_frontmatter()`; `frontmatter.py` больше не портит YAML-списки и булевы значения; `import_core.py` помечает обработанные элементы очереди. |
| 4 | `0004-fix-mcp-fix-kb_get_note-tuple-close-6-privacy-leaks-.patch` | **Critical / Privacy & MCP** | Закрывает 6 утечек приватных заметок и источников в `graph.py`, `insights.py`, `digest.py` и `mcp_server.py`; исправляет возврат `tuple` в `kb_get_note` и оборачивает текст заметки в `<untrusted_note>`; регистрирует `kb_reject_proposal` в `_LIST_TOOLS`; переводит `kb_digest`/`kb_moc` в `_write_tool`; кэширует `EmbeddingEngine` и `Reranker` в `_Runtime`; добавляет глобальный лимит в `RateLimiter`; чинит обработку `0.0`/`None` для `min_similarity`/`alpha` и валидацию в `kb_add_source`. |
| 5 | `0005-fix-core-cli-E5-prefixes-allowlist-hardening-WAL-bac.patch` | **High / Core & CLI** | Добавляет E5-префиксы `query: ` / `passage: ` в `embeddings.py`; убирает `data/kb_agent.log` из allowlist и закрывает обход CWD/symlink в `self_improvement.py`; переиспользует `EmbeddingEngine` в `pipeline.py`; переводит `process_backup()` на WAL-безопасный `sqlite3.Connection.backup()`, исправляет `process_reindex()`, `process_retry()`, обработку `typer.Exit`, `import_cmd.py`, `sources.py`, сортировку окончаний в `stemmer.py` и опечатки. |
| 6 | `0006-fix-prompts-ci-docs-sync-summarize-answer-prompts-fi.patch` | **High / Prompts & CI** | Добавляет `entities`, `key_claims`, `confidence` и защиту от недоверенных данных в промпты суммаризации и дайджестов, исправляет `kb_search` → `kb_ask_with_sources` и формат цитирования `[[note_id|title]]`, синхронизирует `config/prompts/` ↔ `kb_agent/resources/prompts/`; ограничивает `sync_sources_with_env.py` типами `telegram`/`youtube`; игнорирует комментарии в `check_mypy_baseline.py`; фильтрует `conclusion == "success"` и `expired == false` в `find_previous_state_run.sh`; добавляет `PRAGMA wal_checkpoint(TRUNCATE)` перед `tar` в `collect.yml`; чинит сломанный code fence в `README.md`. |
| 7 | `0007-docs-agents-add-AGENTS.md-and-sync-.cursorrules-and-.patch` | **Medium / Agent DX** | Добавляет корневой `AGENTS.md` с картой архитектуры, командами валидации и инвариантами безопасности; синхронизирует `.cursorrules` и `SKILL.md` с реальным списком MCP-инструментов, 3-уровневой моделью прав и статусом Web UI. |

---

## Пошаговый протокол применения для AI-агента

Выполняй шаги **строго последовательно** из корня репозитория `personal-kb-agent`.

### Шаг 1. Подготовка рабочей ветки
Убедись, что рабочее дерево чистое, и создай отдельную ветку:
```bash
git status --short
# Ожидается пустой вывод. Если есть незакоммиченные правки — остановись и уточни у пользователя.
git checkout -b fix/codereview-security-patches
```

### Шаг 2. Предварительная проверка (`--check`) всех патчей
Укажи путь к распакованной папке `patches/` (например, `PATCH_DIR=/path/to/patches`):
```bash
for p in "$PATCH_DIR"/000*.patch; do
  echo "Checking $(basename "$p")..."
  git apply --check "$p" || exit 1
done
```
> **Если `git apply --check` падает** (например, если в репозитории уже были новые коммиты после `v0.3.0`):
> - Не применяй патчи вслепую через `--reject`.
> - Применяй их по одному через `git am --3way "$p"` и разрешай конфликты вручную, строго сохраняя инварианты из таблицы выше и `AGENTS.md`.

### Шаг 3. Применение серии патчей
Предпочтительный способ (сохраняет историю и сообщения коммитов):
```bash
git am "$PATCH_DIR"/000*.patch
```
Альтернатива (если нужен один squash-коммит):
```bash
for p in "$PATCH_DIR"/000*.patch; do
  git apply "$p" || exit 1
done
```

### Шаг 4. Обязательная верификация после применения
Запусти полный набор проверок проекта:
```bash
python -m compileall -q kb_agent scripts
python scripts/check_prompts_sync.py
ruff check .
python scripts/check_mypy_baseline.py
pytest -q
```

### Шаг 5. Возможные корректировки существующих тестов (ожидаемо после security-фиксов)
Некоторые старые unit-тесты могут проверять прежнее небезопасное или ошибочное поведение. Если после `pytest -q` упадут отдельные тесты, **не откатывай исправление безопасности** — адаптируй тест под новое корректное поведение:
1. **`PromptScanner` / `llm_client`:** если тест ожидал, что `sanitize()` приведёт текст к нижнему регистру, или что `PromptScanner` сработает на одиночное слово `"игнорируй"`, или что `system`-промпт будет изменён — обнови ожидания теста.
2. **`privacy.is_local_provider`:** если тест передавал `("ollama", "https://remote.example")` и ожидал `True` — теперь это намеренно `False` (защита от утечки данных через подмену `base_url`).
3. **`net_security` / `web.py` / `rss.py`:** если тесты мокали `httpx.get` / `httpx.Client` напрямую, они теперь вызывают `safe_fetch_bytes` (внутри используется `httpx.Client(follow_redirects=False)` + DNS-проверка `validate_public_url`). Для unit-тестов с `http://127.0.0.1` или тестовыми доменами мокай `safe_fetch_bytes` или `validate_public_url`.
4. **`mcp_server`:** `kb_get_note` теперь возвращает содержимое внутри `<untrusted_note>...</untrusted_note>`, а `kb_digest` и `kb_moc` зарегистрированы как write-инструменты (с rate limit). Приватные заметки по умолчанию скрыты во всех MCP-вызовах.
5. **`webui/app.py`:** при тесте через `TestClient` (host `testserver`) убедись, что `TrustedHostMiddleware` не блокирует тестовый хост или передавай `base_url="http://localhost"`.

### Шаг 6. Откат при необходимости
Если нужно отменить применение патчей:
```bash
git am --abort 2>/dev/null || true
git checkout -
git branch -D fix/codereview-security-patches
```

---

## Что сознательно оставлено на следующий этап (P2/P3)

После стабилизации и прохождения CI следующими задачами для AI-агента / разработчика рекомендуется взять:
1. **Добавить новые unit/security-тесты** на все закрытые уязвимости: SSRF-редиректы на `169.254.169.254` / `127.0.0.1`, symlink-escape в `local_files.py`, CRLF в `email.py`, 6 MCP privacy-векторов, `SAVEPOINT` при сбое `_apply_change()`, `PendingManager` с истёкшим TTL, `KB_WEBUI_TOKEN`.
2. **Протокольные MCP-тесты** поверх реального JSON-RPC stdio-транспорта (`initialize`, `tools/list`, `tools/call`).
3. **Декомпозиция крупных модулей:** разбить `kb_agent/storage/state.py` (~1800 строк) на репозитории (`notes_repo`, `queue_repo`, `graph_repo`, `memory_repo`, `migrations`) и `kb_agent/agents/mcp_server.py` на модули обработчиков.
4. **Продуктовые улучшения из отчёта (`CODEREVIEW_REPORT.md`):** добавить `kb_capture` для быстрого захвата заметок из AI-чата, `kb_batch_get_notes` для снижения числа round-trips, `kb_search_facets` и фоновый `watch`-режим.
