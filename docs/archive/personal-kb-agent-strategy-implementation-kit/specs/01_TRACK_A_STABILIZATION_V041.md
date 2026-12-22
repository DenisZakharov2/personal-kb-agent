# ТЗ 01 — Трек A: Стабилизация, гигиена и устранение долга (`v0.4.1`)

## 1. Статус готовности
**Все кодовые и документационные изменения Трека A уже оформлены в виде 6 проверенных git-патчей** в каталоге `patches/`. Агенту нужно применить патчи по порядку, удалить каталог `CodereviewKB/` из git и прогнать Release Gate.

## 2. Матрица соответствия патчей

| Патч | Затрагиваемые файлы | Что исправляет |
|---|---|---|
| `0001-fix-security-route-X-source-through-safe_fetch_bytes.patch` | `kb_agent/sources/x.py` | Переводит `collect_x_source` с прямого `httpx.Client(follow_redirects=True)` на `safe_fetch_bytes` (проверка редиректов, SSRF, лимит 10 МБ; сохраняет `transport` для тестов). |
| `0002-fix-perf-two-phase-semantic_search-hydration-and-E5-.patch` | `kb_agent/storage/state.py`, `kb_agent/core/memory.py` | 1) Двухфазная выборка в `StateManager.semantic_search`: сначала читаются только векторы без `n.content`, норма запроса `na` считается один раз, а полный текст загружается только для top-K `note_id`. 2) `MemoryEngine._rerank` передаёт `is_query=True` для запроса и `is_query=False` для фактов памяти (корректные E5-префиксы `query:` / `passage:`). |
| `0003-fix-mcp-offload-synchronous-MCP-tool-execution-to-de.patch` | `kb_agent/storage/state.py`, `kb_agent/agents/mcp_server.py` | Выносит синхронное исполнение `_call_tool_sync` в выделенный однопоточный `ThreadPoolExecutor(max_workers=1)` внутри `_Runtime` (не блокирует asyncio event loop MCP-сервера, сериализует доступ к SQLite, корректно закрывается в `close()`; в `StateManager.connect()` добавлен `check_same_thread=False`). |
| `0004-chore-versions-sync-SKILL.md-to-0.4.0-add-check_vers.patch` | `SKILL.md`, `.gitignore`, `scripts/check_versions_sync.py` | Синхронизирует `SKILL.md` (`0.3.0` → `0.4.0`, `Pocket` → `X (Twitter)` + импорт), добавляет `CodereviewKB/` в `.gitignore`, добавляет CI-скрипт `scripts/check_versions_sync.py`. |
| `0005-docs-prompts-cli-cleanup-and-sync.patch` | `AGENTS.md`, `README.md`, `README.en.md`, `config/prompts/*.md`, `kb_agent/resources/prompts/*.md`, `kb_agent/cli/main.py`, `kb_agent/cli/commands/{ask,feedback,self_improve,sources}.py` | Исправляет пути и список источников в `AGENTS.md`; актуализирует подзаголовки и таблицы 27 MCP-инструментов в `README.md` и `README.en.md` (с нативной редактурой EN); убирает `(Этап N)` / `(Stage 4)` из промптов и CLI `--help`; синхронизирует `summarize_prompt_en.md` с русской версией. |
| `0006-test-v0.4.1-add-regression-tests-for-SSRF-semantic_s.patch` | `tests/test_v041_strategy_fixes.py` | Добавляет 5 регрессионных тестов: блокировка SSRF-редиректа в `x.py`, двухфазный `semantic_search` с фильтрацией `is_private=1`, E5-флаги `is_query` в `MemoryEngine._rerank`, проверка существования всех путей из `AGENTS.md`, проверка отсутствия `(Этап N)` в промптах и CLI. |

## 3. Дополнительные ручные действия агента после `git am`

1. **Удаление артефактов прошлого ревью:**
   ```bash
   git rm -r CodereviewKB
   git commit -m "chore(repo): remove committed CodereviewKB artifacts"
   ```
2. **Подключение `check_versions_sync.py` в CI:**
   В `.github/workflows/*.yml` (в джобе линтинга/проверок рядом с `check_prompts_sync.py`) добавить шаг:
   ```yaml
   - name: Check versions sync
     run: python scripts/check_versions_sync.py
   ```
3. **Архивация исторических аудитов (опционально):**
   Переместить старые файлы из `docs/audits/` и `docs/history/` в `docs/archive/` с коротким `docs/archive/README.md`, обновив ссылки в `README.md`, если они есть.

## 4. Критерии готовности (DoD)
- [ ] Все 6 патчей применены без конфликтов.
- [ ] `pytest -q`, `ruff check .`, `python scripts/check_mypy_baseline.py`, `python scripts/check_prompts_sync.py`, `python scripts/check_versions_sync.py` завершаются с кодом `0`.
- [ ] `CodereviewKB/` удалена из git-индекса.
