# ТЗ 03 — Трек C: Agent-First Knowledge Layer / MCP 2.0 (`v0.5.5`)

**Предусловие:** Трек B (`v0.5.0`) завершён: `kb_agent/agents/mcp/` разбит на модули, `note_chunks` и `embedding_blob` работают.

---

## C1. Нативные MCP Resources и Resource Templates

### Модуль `kb_agent/agents/mcp/resources.py`
Реализовать `@app.list_resources()`, `@app.list_resource_templates()` и `@app.read_resource(uri: AnyUrl)`. В `InitializationOptions` включить `resources=ResourcesCapability(subscribe=False, listChanged=False)`.

### Спецификация URI

| URI / Template | Тип | MIME | Источник данных | Инварианты безопасности |
|---|---|---|---|---|
| `kb://profile` | Static Resource | `application/json` | `user_profile.yaml` (только `topics`, `goals`, `language`, `interests`) | Исключить любые пути, токены и PII |
| `kb://moc` | Static Resource | `text/markdown` | `build_moc(state, include_private=False)` или `vault/MOC.md` | `include_private=False` |
| `kb://digests/latest` | Static Resource | `text/markdown` | Последняя запись из `digests` | Не включает приватные заметки |
| `kb://metrics` | Static Resource | `application/json` | `get_metrics(state)` | Только агрегаты, без контента |
| `kb://notes/{note_id}` | Resource Template | `text/markdown` | `state.get_note(note_id)` | Отказ (`ValueError("note not found")`) если `is_private=1` или источник исключён; контент обёрнут в `<untrusted_note>` |
| `kb://topics/{topic}` | Resource Template | `application/json` | `state.list_notes_by_topic(topic, include_private=False, limit=50)` | Только заголовки, теги, `note_id`, дата |
| `kb://sessions/{session_id}` | Resource Template | `application/json` | `state.get_session(session_id)` + `list_memories(session_id=...)` | Только факты выбранной сессии |

### Критерии готовности (DoD) C1
- [ ] `list_resources()` возвращает 4 статических ресурса, `list_resource_templates()` — 3 шаблона.
- [ ] Негативный тест: `read_resource("kb://notes/<private_id>")` возвращает ошибку и не раскрывает заголовок/контент.

---

## C2. Встроенные MCP Prompts

### Модуль `kb_agent/agents/mcp/prompts.py`
Реализовать `@app.list_prompts()` и `@app.get_prompt(name, arguments)` + включить `prompts=PromptsCapability(listChanged=False)`.

| Имя промпта | Аргументы | Назначение |
|---|---|---|
| `kb_brief` | `topic: str`, `period: str = "weekly"`, `lang: str = "ru"` | Системная инструкция + вызов `kb_context_pack` для сжатого брифа по теме за период с цитатами `[[note_id|title]]` |
| `kb_compare_positions` | `topic: str`, `lang: str = "ru"` | Сравнение аргументов «за/против» и связей `contradicts` по теме |
| `kb_find_gaps` | `goal: str`, `lang: str = "ru"` | Сопоставление цели пользователя с текущей KB и выявление пробелов |
| `kb_literature_review` | `query: str`, `lang: str = "ru"` | Структурированный обзор накопленных источников с указанием `confidence` и дат |

### Критерии готовности (DoD) C2
- [ ] Все 4 промпта валидируют обязательные аргументы и поддерживают `lang` (`ru`/`en`).

---

## C3. Агрегированный инструмент `kb_context_pack`

### Назначение
Сборка готового, защищённого, ограниченного по токенам контекста для текущей задачи AI-агента **за 1 MCP-вызов**.

### Pydantic-схема ввода (`ToolTier.READ_ONLY`)
```python
class ContextPackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(..., min_length=2, max_length=1000, description="Описание текущей задачи агента")
    max_tokens: int = Field(default=2000, ge=300, le=12000)
    session_id: str | None = Field(default=None, max_length=128)
    namespace: str = Field(default="default", max_length=64)
    topic: str | None = Field(default=None, max_length=128)
    include_contradictions: bool = Field(default=True)
    include_memories: bool = Field(default=True)
```

### Алгоритм упаковки (детерминированный бюджет токенов)
1. Оценка токенов: `estimate_tokens(text) = max(1, len(text) // 3)` (консервативная оценка для кириллицы/латиницы).
2. Распределение бюджета:
   - 65% → релевантные чанки заметок (гибридный поиск FTS5 + `note_chunks` RRF, `include_private=False`, фильтр `topic` при наличии);
   - 20% → релевантные факты из `agent_memories` (с приоритетом `session_id` и фильтром `namespace`);
   - 15% → связанные сущности (`note_entities`) и противоречия (`note_links` с `link_type='contradicts'`) для отобранных заметок.
3. Дедупликация: не более 2 чанков из одной заметки; отбрасывание чанков с Jaccard-перекрытием > 0.75.
4. Безопасность: текст каждого чанка оборачивается в `<untrusted_note id="..." title="...">...</untrusted_note>`.
5. `structuredContent`:
   ```json
   {
     "task": "...",
     "budget": {"max_tokens": 2000, "tokens_used": 1840, "truncated": false},
     "notes": [{"note_id": "...", "title": "...", "topic": "...", "score": 0.89, "source_url": "...", "excerpt": "<untrusted_note>...</untrusted_note>"}],
     "memories": [{"memory_id": "...", "content": "...", "importance": 4, "session_id": "..."}],
     "entities": ["..."],
     "contradictions": [{"source_note_id": "...", "target_note_id": "..."}]
   }
   ```

### Критерии готовности (DoD) C3
- [ ] `tokens_used <= max_tokens` при любом объёме базы.
- [ ] Приватные заметки и исключённые источники гарантированно отсутствуют во всех 4 секциях ответа.

---

## C4. Инструменты агентской записи знаний и срочного захвата

| Инструмент | Уровень прав (`ToolTier`) | Входные параметры | Поведение и защита |
|---|---|---|---|
| `kb_draft_note` | `DIRECT_WRITE` (rate-limited) | `title`, `topic`, `content`, `tags: list[str]`, `source_note_ids: list[str] = []` | Пишет Markdown-черновик **строго** в `vault/Drafts/<slug>.md` (`status: draft`, `created_by: agent`) через `atomic_write_text` + `is_relative_to(vault_dir / "Drafts")`. Не перезаписывает существующие файлы (добавляет суффикс `-2`, `-3`). Индексирует с `topic="Drafts"` или помечает тегом `agent_draft`. |
| `kb_append_to_note` | `PENDING_WRITE` | `note_id`, `section_title`, `content` | Проверяет, что заметка существует и `is_private == 0`. Создаёт `pending_change` типа `append_note` с diff-превью; применяется только через `kb-agent confirm <id>`. |
| `kb_link_notes` | `DIRECT_WRITE` (rate-limited) | `source_note_id`, `target_note_id`, `link_type: Literal["related","supports","contradicts","extends"]` | Проверяет существование и `is_private == 0` у обеих заметок; пишет в `note_links` идемпотентно. |
| `kb_ingest_url` | `DIRECT_WRITE` (rate-limited) | `url: str`, `topic_hint: str | None = None` | Валидирует URL через `validate_public_url(url)` (блокирует SSRF/localhost/приватные IP), проверяет дубликат в `processed`/`raw_queue`, ставит задачу в `raw_queue` (`source_id='agent_ingest'`). Не скачивает бесконтрольно; скачивание выполняет стандартный `web`/`youtube` сборщик. |

### Критерии готовности (DoD) C4
- [ ] Тест path-traversal для `kb_draft_note(title="../../etc/passwd")` подтверждает запись строго внутри `vault/Drafts/`.
- [ ] Тест SSRF для `kb_ingest_url("http://169.254.169.254/latest/meta-data/")` возвращает `validation_error`.
- [ ] `PendingManager` поддерживает новый тип заявки `append_note` с атомарной записью в vault + обновлением `notes` и `notes_fts`.

---

## C5. Streamable HTTP транспорт и пространства имён памяти

### 1. Транспорт Streamable HTTP
- В `kb_agent/cli/main.py` расширить `kb-agent mcp-serve`:
  - `--transport [stdio|http]` (по умолчанию `stdio`);
  - `--host 127.0.0.1`, `--port 8765`.
- **Инвариант безопасности:** при `host not in ("127.0.0.1", "localhost", "::1")` запуск запрещён без переменной окружения `KB_MCP_TOKEN` (аналогично `KB_WEBUI_TOKEN`). Все HTTP-запросы при заданном `KB_MCP_TOKEN` проверяют `Authorization: Bearer <token>` через `hmac.compare_digest`.

### 2. Пространства имён и провенанс в `agent_memories`
```sql
ALTER TABLE agent_memories ADD COLUMN namespace TEXT NOT NULL DEFAULT 'default';
ALTER TABLE agent_memories ADD COLUMN agent_id TEXT;
ALTER TABLE agent_memories ADD COLUMN source_note_ids TEXT; -- JSON list[str]
CREATE INDEX IF NOT EXISTS idx_agent_memories_ns ON agent_memories(namespace);
```
- `kb_remember` принимает опциональные `namespace="default"`, `agent_id=None`, `source_note_ids=[]`.
- `kb_recall` принимает `namespace="default"` и `include_shared: bool = True` (возвращает факты из указанного `namespace` + `"default"`).

### Критерии готовности (DoD) C5
- [ ] HTTP-транспорт отклоняет запросы без валидного Bearer-токена (401) и запрещает бинд на `0.0.0.0` без `KB_MCP_TOKEN`.
- [ ] Тест подтверждает изоляцию фактов между `namespace="coder"` и `namespace="researcher"` при `include_shared=False`.
