# ТЗ 02 — Трек B: Архитектурная модернизация и масштабируемость (`v0.5.0`)

**Предусловие:** Трек A (`v0.4.1`) полностью применён и зелёный по всем проверкам.

---

## B1. Декомпозиция `kb_agent/storage/state.py` на доменные репозитории

### Цель
Разбить 2 603-строчный монолит `StateManager` (78 методов, 20 таблиц) на изолированные модули ≤ 500 строк **без поломки обратной совместимости** существующих импортов `from kb_agent.storage.state import StateManager`.

### Целевая структура пакета `kb_agent/storage/`
```text
kb_agent/storage/
├── __init__.py
├── db.py                 # Database: connect/close, WAL PRAGMA, transaction()/savepoint(), init_db(), backup()
├── migrations.py         # _SCHEMA + функции миграций (включая _migrate_feedback_allow_zero и новые миграции B3)
├── repos/
│   ├── __init__.py
│   ├── queue.py          # QueueRepository: enqueue, get_queue_item*, update_queue_item_content, set_queue_item_note_id, claim_next, release_lease, mark_*, list_queue, is_processed, mark_processed_key
│   ├── notes.py          # NotesRepository: index_note, remove_from_index, save/get_raw_content, get_note*, set_note_archived, merge_notes, rebuild_fts, _build_fts_query, _build_filters, search, count, list_notes_by_*
│   ├── embeddings.py     # EmbeddingRepository: save/get/list/delete_embedding, save/delete_note_chunks, semantic_search (BLOB + chunks)
│   ├── graph.py          # GraphRepository: save/get_note_facts, get_notes_by_entity, list_entities, get_note_links, add_link
│   ├── memory.py         # MemoryRepository: add_memory, recall_memories, list_memories, forget_memory, cleanup_expired_memories, touch/get/save/list_session*
│   └── meta.py           # MetaRepository: sources CRUD, feedback, prompt_history, prompt_proposals, activate_prompt_version, digests, generation_log, stats
├── state.py              # Тонкий фасад StateManager (делегирует 78 методов в repos/*, хранит db: Database)
├── pending.py            # Без изменений публичного API; использует db.connect()
├── vault.py              # Без изменений публичного API
└── catalog.py            # Без изменений публичного API
```

### Требования к реализации `Database` (`kb_agent/storage/db.py`)
- Использовать единый экземпляр `Database(db_path)` для всех репозиториев внутри одного `StateManager`.
- Добавить контекстный менеджер `savepoint(name: str)` и метод `backup_to(dest_path: Path)` поверх `sqlite3.Connection.backup()`.
- Перед выполнением любой деструктивной миграции схемы автоматически создавать резервную копию `<db_path>.bak.<utc_ts>` (если файл БД уже существует и не пуст).

### Критерии готовности (DoD) B1
- [ ] Ни один файл в `kb_agent/storage/` не превышает 500 строк.
- [ ] `StateManager` сохраняет все 78 публичных методов с идентичными сигнатурами и типами (`mypy` baseline = `0`).
- [ ] Все тесты в `tests/test_state.py`, `tests/test_lease_concurrency.py`, `tests/test_pending.py`, `tests/test_fts_dedup.py`, `tests/test_merge.py` проходят без правок.

---

## B2. Модульный рефакторинг `kb_agent/agents/mcp_server.py`

### Цель
Убрать 977-строчный монолит `handle_call_tool` / `_call_tool_sync`, перейдя на декларативный реестр инструментов с Pydantic-схемами ввода.

### Целевая структура пакета `kb_agent/agents/mcp/`
```text
kb_agent/agents/mcp/
├── __init__.py
├── runtime.py            # _Runtime (кэш config/state/llm/embeddings/reranker + ThreadPoolExecutor(max_workers=1)), _RateLimiter, reset_runtime()
├── registry.py           # ToolSpec, ToolTier(READ_ONLY, DIRECT_WRITE, PENDING_WRITE), @register_tool(...)
├── helpers.py            # _error_result, _ok_text, _wrap_untrusted_note, общие валидаторы
├── tools_search.py       # kb_search, kb_get_note, kb_semantic_search, kb_hybrid_search, kb_ask_with_sources, kb_get_insights, kb_metrics
├── tools_memory.py       # kb_remember, kb_recall, kb_forget, kb_summarize_session
├── tools_graph.py        # kb_get_entity, kb_graph_neighbors, kb_export_graph, kb_detect_contradictions
├── tools_generation.py   # kb_digest, kb_moc
├── tools_admin.py        # kb_sources_status, kb_list_proposals, kb_get_proposal, kb_add_source, kb_remove_source, kb_enable_source, kb_update_profile, kb_revert_prompt, kb_reject_proposal, kb_propose_merge
└── server.py             # Server("kb-agent"), handle_list_tools(), handle_call_tool(), main()
```
Файл `kb_agent/agents/mcp_server.py` остаётся тонким реэкспортом (`app`, `handle_list_tools`, `handle_call_tool`, `reset_runtime`, `main`) для 100% обратной совместимости с CLI и тестами.

### Контракт `@register_tool` (`registry.py`)
```python
class ToolTier(str, Enum):
    READ_ONLY = "read_only"
    DIRECT_WRITE = "direct_write"
    PENDING_WRITE = "pending_write"

def register_tool(
    *,
    name: str,
    description: str,
    tier: ToolTier,
    input_model: type[BaseModel],
    output_schema: dict[str, Any] | None = None,
    annotations: ToolAnnotations | None = None,
) -> Callable[[ToolHandler], ToolHandler]: ...
```
- `inputSchema` генерируется из `input_model.model_json_schema()` с `additionalProperties: False` (`model_config = ConfigDict(extra="forbid")`).
- Диспетчер `handle_call_tool`:
  1. Проверяет `_limiter.allow(name)`.
  2. Ищет `spec = REGISTRY.get(name)` → иначе `unknown_tool`.
  3. Валидирует `args = spec.input_model.model_validate(arguments or {})` → иначе `validation_error`.
  4. Выполняет `spec.handler(ctx, args)` через `loop.run_in_executor(_runtime.get_executor(), ...)`.

### Критерии готовности (DoD) B2
- [ ] Тест проверяет `set(t.name for t in await handle_list_tools()) == set(REGISTRY.keys())` (ровно 27 инструментов до Трека C).
- [ ] `handle_call_tool` занимает < 40 строк.
- [ ] `tests/test_mcp.py` и `tests/test_mcp_initialize.py` проходят без изменений.

---

## B3. Векторное хранилище (`BLOB` + `numpy`/`sqlite-vec`), чанкинг `note_chunks` и кэш памяти

### Схема миграции SQLite (добавить следующий номер версии в `_SCHEMA`)
```sql
-- 1. Бинарный формат векторов для существующей таблицы note_embeddings (обратная совместимость с TEXT embedding)
ALTER TABLE note_embeddings ADD COLUMN embedding_blob BLOB;

-- 2. Таблица чанков заметок для точного RAG по длинным документам
CREATE TABLE IF NOT EXISTS note_chunks (
    chunk_id TEXT PRIMARY KEY,
    note_id TEXT NOT NULL REFERENCES notes(note_id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    char_start INTEGER NOT NULL DEFAULT 0,
    char_end INTEGER NOT NULL DEFAULT 0,
    embedding_blob BLOB NOT NULL,
    model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_note_chunks_note_id ON note_chunks(note_id);

-- 3. Кэш эмбеддингов в долговременной памяти агента
ALTER TABLE agent_memories ADD COLUMN embedding_blob BLOB;
ALTER TABLE agent_memories ADD COLUMN embedding_model TEXT;
```

### Кодирование и расчёт сходства (`kb_agent/core/vector_math.py`)
- Сериализация: `pack_vector(vec: Sequence[float]) -> bytes` через `array("f", vec).tobytes()` (предварительно L2-нормализовать вектор, чтобы косинусное сходство сводилось к скалярному произведению `dot(a, b)`!).
- Десериализация и batch-поиск:
  - Если установлен `numpy`: `mat = np.frombuffer(buf, dtype=np.float32).reshape(n, dim); scores = mat @ q_vec` (векторизованный BLAS dot product).
  - Fallback без `numpy`: `array("f")` + `math.fsum` / `sum(map(operator.mul, a, b))`.
- Миграция существующих данных: при `save_embedding` писать и `embedding_blob`, и (опционально для совместимости) `embedding`; при чтении предпочитать `embedding_blob`, а при `None` делать ленивый fallback на `json.loads(embedding)`.

### Алгоритм чанкинга (`kb_agent/core/embeddings.py`)
- Для заметок короче 1 800 символов — 1 чанк (весь текст).
- Для заметок ≥ 1 800 символов — разбиение по абзацам/предложениям на чанки ~1 600–2 200 символов (~400–550 токенов) с перекрытием ~300 символов (~80 токенов).
- При поиске по `note_chunks`:
  1. Находим top-`limit * 4` чанков по косинусному сходству с фильтрами `is_archived=0`, `is_private=0`.
  2. Группируем по `note_id`: итоговый скор заметки = `0.8 * max_chunk_sim + 0.2 * second_chunk_sim` (или `max_chunk_sim`, если чанк один).
  3. Возвращаем top-`limit` заметок вместе с `best_chunk_text` (лучший фрагмент для RAG и `kb_context_pack`).

### Кэширование эмбеддингов в `MemoryEngine` (`kb_agent/core/memory.py`)
- В `MemoryEngine.remember(...)`: если `embedding_engine` доступен, сразу считать `embed(content, is_query=False)` и сохранять `embedding_blob` + `embedding_model` в `agent_memories`.
- В `MemoryEngine._rerank(...)`: читать готовый `embedding_blob` из кандидата; пересчитывать на лету только для старых записей, у которых `embedding_blob IS NULL` (и дописывать кэш в БД).

### Критерии готовности (DoD) B3
- [ ] Бенчмарк `scripts/bench_semantic.py` на 10 000 векторов (dim=384) показывает p95 < 100 мс с `numpy` и < 300 мс на fallback.
- [ ] `MemoryEngine.recall()` не вызывает `engine.embed()` повторно для уже кэшированных фактов памяти.
- [ ] Удаление заметки каскадно очищает `note_chunks`.

---

## B4. Единый источник правды для промптов и очистка CLI

### Что сделать
1. В `kb_agent/core/prompts.py` (и местах чтения промптов):
   - Если существует пользовательский файл `<config_dir>/prompts/<name>.md` — читать его (сохраняя проверку `is_relative_to`).
   - Иначе читать встроенный ресурс из `importlib.resources.files("kb_agent.resources.prompts").joinpath(f"{name}.md")`.
   - `config/prompts/` перевести в статус пользовательских оверрайдов (обновить `scripts/check_prompts_sync.py` под режим проверки только существующих оверрайдов или оставить дефолты в `resources/prompts/`).
2. Разнести `kb_agent/cli/commands/p3.py` на `digest.py`, `graph.py`, `metrics.py` и подключить их в `kb_agent/cli/main.py` с сохранением всех имён CLI-команд.

### Критерии готовности (DoD) B4
- [ ] Приложение корректно стартует и работает, если каталог `config/prompts/` отсутствует.
- [ ] Файл `kb_agent/cli/commands/p3.py` удалён; `kb-agent digest`, `kb-agent moc`, `kb-agent graph`, `kb-agent metrics` работают без изменений CLI-интерфейса.
