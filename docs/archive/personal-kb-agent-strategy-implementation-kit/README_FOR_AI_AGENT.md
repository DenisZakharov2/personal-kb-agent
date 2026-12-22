# README_FOR_AI_AGENT — Комплект имплементации стратегии `personal-kb-agent` (`v0.4.1 → v0.6.0`)

Этот архив содержит **полный инженерный пакет** для пошагового внедрения стратегии развития `personal-kb-agent`:
- **6 готовых, проверенных через `git apply --check` патчей** для немедленного закрытия трека A (`v0.4.1`) и быстрых побед трека B;
- **4 детальных технических задания (`specs/`)** со схемами БД, сигнатурами, контрактами MCP, алгоритмами и критериями готовности (DoD) для самостоятельной реализации треков B (`v0.5.0`), C (`v0.5.5`) и D (`v0.6.0`);
- **Утверждённую стратегию развития (`STRATEGY.md`)**.

---

## Содержимое комплекта

```text
personal-kb-agent-strategy-implementation-kit/
├── README_FOR_AI_AGENT.md                         # Вы здесь: мастер-инструкция и порядок выполнения
├── STRATEGY.md                                    # Полная стратегия развития (v0.4.1 → v0.6.0)
├── patches/                                       # Проверенные git-патчи (применять строго по порядку 0001→0006)
│   ├── 0001-fix-security-route-X-source-through-safe_fetch_bytes.patch
│   ├── 0002-fix-perf-two-phase-semantic_search-hydration-and-E5-.patch
│   ├── 0003-fix-mcp-offload-synchronous-MCP-tool-execution-to-de.patch
│   ├── 0004-chore-versions-sync-SKILL.md-to-0.4.0-add-check_vers.patch
│   ├── 0005-docs-prompts-cli-fix-AGENTS.md-paths-update-READMEs-.patch
│   └── 0006-test-v0.4.1-add-regression-tests-for-SSRF-semantic_s.patch
└── specs/                                         # Исчерпывающие ТЗ по каждому релизу
    ├── 01_TRACK_A_STABILIZATION_V041.md           # Детали патчей 0001–0006 + ручная очистка CodereviewKB/
    ├── 02_TRACK_B_MODULAR_CORE_AND_VECTORS_V050.md # Декомпозиция state.py/mcp_server.py, BLOB-векторы, note_chunks
    ├── 03_TRACK_C_MCP_2_0_AGENT_FIRST_V055.md     # MCP Resources/Prompts, kb_context_pack, запись агента, HTTP, namespaces
    └── 04_TRACK_D_SECOND_BRAIN_HUMAN_UX_V060.md   # Двусторонний sync Obsidian, Web UI, Entity Resolution, Capture, Anki
```

---

## Ненарушимые инварианты (проверять перед КАЖДЫМ коммитом)

1. **SSRF:** все внешние HTTP-запросы к пользовательским URL идут строго через `kb_agent/utils/net_security.py` (`safe_fetch_bytes` / `validate_public_url`).
2. **Приватность по умолчанию:** во всех внешних интерфейсах (MCP Tools, MCP Resources, `kb_context_pack`, Web UI, дайджесты, MOC, граф) `include_private=False` по умолчанию и соблюдается `llm.is_source_excluded(...)`.
3. **Защита от Prompt Injection:** `PromptScanner` никогда не применяется к сообщениям `role == "system"`; содержимое заметок в LLM и MCP всегда оборачивается в `<untrusted_note>...</untrusted_note>`.
4. **Атомарность SQLite:** многошаговые изменения состояния выполняются в `BEGIN IMMEDIATE` + `SAVEPOINT`; перед необратимой миграцией схемы выполняется бэкап через `sqlite3.Connection.backup()`.
5. **Безопасность путей:** запись в vault/config — только через `atomic_write_text` с проверкой `resolved.is_relative_to(base.resolve())`.
6. **Zero-regression Gate:** `pytest -q`, `ruff check .`, `python scripts/check_mypy_baseline.py` (`0` ошибок), `python scripts/check_prompts_sync.py`, `python scripts/check_versions_sync.py`.

---

## Порядок выполнения для AI-агента

### Этап 1. Применение патчей `v0.4.1` (Трек A + quick-wins B3)

Выполните из корня репозитория `personal-kb-agent` на чистой ветке (например, `git checkout -b feat/v0.4.1-stabilization`):

```bash
# 1. Проверьте чистоту рабочей копии
git status

# 2. Проверьте применимость всех 6 патчей без изменения файлов
for p in /path/to/kit/patches/000*.patch; do
  echo "Checking $p..."
  git apply --check "$p" || exit 1
done

# 3. Примените патчи как отдельные коммиты (сохраняя историю)
git am /path/to/kit/patches/000*.patch
# Если git am недоступен — используйте последовательный git apply + git commit:
# for p in /path/to/kit/patches/000*.patch; do git apply "$p" && git add -A && git commit -m "apply $(basename "$p")"; done

# 4. Удалите забытые артефакты прошлого код-ревью из git-дерева (задача HYG-01)
if [ -d "CodereviewKB" ]; then
  git rm -r CodereviewKB
  git commit -m "chore(repo): remove committed CodereviewKB review artifacts"
fi

# 5. Запустите полный прогон проверок
pytest -q
ruff check .
python scripts/check_mypy_baseline.py
python scripts/check_prompts_sync.py
python scripts/check_versions_sync.py
```

**Опционально при тегировании `v0.4.1`:** обновите версию `0.4.0` → `0.4.1` синхронно в `pyproject.toml`, `SKILL.md` и добавьте секцию `## [0.4.1]` в `CHANGELOG.md`, затем перепроверьте `python scripts/check_versions_sync.py`.

### Этап 2. Реализация `v0.5.0` (Трек B — Модульное ядро и векторы)
- Прочитайте `specs/02_TRACK_B_MODULAR_CORE_AND_VECTORS_V050.md`.
- Выполняйте задачи строго по порядку: **B1** (`storage/repos/*` с сохранением фасада `StateManager`) → **B2** (`agents/mcp/*` с `@register_tool`) → **B3** (миграция `embedding_blob` + таблица `note_chunks` + `agent_memories.embedding_blob`) → **B4** (единый источник промптов + разделение `cli/commands/p3.py`).
- После каждого подблока запускайте полный Release Gate.

### Этап 3. Реализация `v0.5.5` (Трек C — MCP 2.0 / Agent-First)
- Прочитайте `specs/03_TRACK_C_MCP_2_0_AGENT_FIRST_V055.md`.
- Реализуйте **C1** (7 MCP Resources) → **C2** (4 MCP Prompts) → **C3** (`kb_context_pack`) → **C4** (`kb_draft_note`, `kb_append_to_note`, `kb_link_notes`, `kb_ingest_url`) → **C5** (Streamable HTTP + `agent_memories.namespace`).
- Обновите `SKILL.md`, `AGENTS.md`, `README.md`, `README.en.md` и прогоните security-тесты на приватность и SSRF.

### Этап 4. Реализация `v0.6.0` (Трек D — Second Brain 2.0 для человека)
- Прочитайте `specs/04_TRACK_D_SECOND_BRAIN_HUMAN_UX_V060.md`.
- Реализуйте **D1** (`kb-agent sync` двусторонний sync с Obsidian) → **D2** (интерактивный Web UI с CSRF, Approve/Reject и оценками 1–5) → **D3** (Entity Resolution + `entity_aliases`) → **D4** (`kb-agent capture` и опциональные extras `bot`/`audio`) → **D5** (целевые брифинги и экспорт карточек Anki/Markdown).

---

## Процедура отката

Если любой из патчей `0001–0006` не прошёл тесты в локальной среде:
```bash
git am --abort 2>/dev/null || true
git reset --hard <base_commit_before_patches>
```
При миграции схемы SQLite в треках B/C/D используйте автоматически созданный бэкап `<db_path>.bak.<timestamp>` (создаётся через `sqlite3.Connection.backup()`).
