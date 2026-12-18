# Глубокий Code Review и план развития `personal-kb-agent`

**Объект аудита:** `personal-kb-agent` (`v0.3.0`)

**Охват:** 69 Python-модулей (`18 243` LOC в `kb_agent/`), 54 тестовых файла (`518` тестов), 8 промптов, 4 GitHub Actions workflow, скрипты, `SKILL.md`, `.cursorrules`, `pyproject.toml`, `README.md` / `README.en.md`, `docs/`.

**Дата аудита:** 18 декабря 2026

## 1. Резюме аудита (Executive Summary)

Репозиторий демонстрирует зрелую инженерную дисциплину в базовых вещах: `mypy` baseline сведён к `0` ошибок, настроены проверки синхронизации промптов (`scripts/check_prompts_sync.py`), есть обширный набор unit-тестов (`518` тест-функций) и продуманная концепция «Второго мозга» с human-in-the-loop подтверждением (`pending_changes`) и MCP-интеграцией.

Тем не менее, глубокий построчный аудит выявил **системные критические дефекты**, скрытые за недостаточным интеграционным покрытием: ошибки сериализации MCP-протокола, утечки приватных заметок через 6 MCP-инструментов, самоповреждение системных промптов сканером инъекций, падения SQLite-транзакций, SSRF/symlink-уязвимости и серьёзные `O(N²)` / `N+1` узкие места.

| Критичность | Баги и логика | Безопасность и приватность | Производительность и архитектура | Опечатки и дрейф доков | Итого | 
| ----- | ----- | ----- | ----- | ----- | ----- | 
| **Critical** | 6 | 5 | 0 | 0 | **11** | 
| **High** | 13 | 12 | 7 | 0 | **32** | 
| **Medium** | 24 | 8 | 10 | 2 | **44** | 
| **Low** | 6 | 1 | 3 | 18 | **28** | 
| **Всего** | **49** | **26** | **20** | **20** | **115** | 

### Топ-5 системных рисков (требуют немедленного исправления)

1. **Сломанный MCP-контракт и дыры в приватности:** `kb_get_note` возвращает `list` вместо 2-`tuple` (падает на реальном MCP-транспорте), `kb_reject_proposal` отсутствует в `_LIST_TOOLS`, а заметки с `is_private=1` утекают через 6 MCP-инструментов.

2. **Саморазрушение системных промптов и потеря классификации тем:** `LLMClient._prepare_messages()` прогоняет `role="system"` через `PromptScanner` с гиперчувствительным regex (` правило`, ` инструкция`, ` промпт`, `override`), редактируя и переводя в нижний регистр даже системный промпт LLM-судьи; `topics_hint` отбрасывается при любом переданном `system_prompt`.

3. **Повреждение данных и сбои транзакций SQLite:** `confirm_change()` падает с `no such column: updated_at` на истёкших заявках и коммитит полуприменённые изменения при ошибке; `rebuild_fts(None)` безвозвратно очищает FTS5-индекс; `CoreImporter` оставляет импорт в `state='new'`.

4. **Классические уязвимости сбора данных:** SSRF + redirect-SSRF без лимита памяти в `web.py` и `rss.py`, выход за пределы каталога через symlink в `local_files.py`, обход `KB_LOCAL_PROCESSING_MODE` через удалённый `base_url` при `provider="ollama"`.

5. **Деградация скорости и раздутый контекст для ИИ-агентов:** `EmbeddingEngine` и `Reranker` (\~470 МБ PyTorch) перезагружаются с диска на каждый MCP-вызов и блокируют asyncio event loop; 26 MCP-инструментов с кириллическими описаниями расходуют \~6 500–8 000 токенов контекста на каждый ход агента.

## 2. Критические и высокоприоритетные баги (Bugs & Logic Errors)

### 2.1. MCP-сервер (`kb_agent/agents/mcp_server.py`)

#### \[CRIT-B1\] `kb_get_note` возвращает `list` вместо 2-`tuple`, ломая сериализацию MCP

* **Файл:** `kb_agent/agents/mcp_server.py:1155` (слепая зона теста: `tests/test_security_privacy.py:68-72`)

* **Проблема:**

  ```
  # Строка 1155 (ОШИБКА — список из 2 элементов, а не кортеж):
  return [TextContent(type="text", text="\n".join(lines)), note_output.model_dump()]
  # Для сравнения, корректно в kb_search (строка 1111):
  return [TextContent(type="text", text=result_text)], search_output.model_dump()
  
  ```

  Диспетчер `mcp` SDK проверяет `isinstance(result, tuple) and len(result) == 2` для разделения `(content, structuredContent)`. Возврат `list` заставляет SDK валидировать `dict` как `ContentBlock` и падать с `ValidationError`. Тест `test_security_privacy.py:70` вызывает корутину напрямую без транспортного слоя `Server`, скрывая сбой.

* **Исправление:** Заменить на `return [TextContent(type="text", text="\n".join(lines))], note_output.model_dump()` и добавить протокольный тест через `mcp.shared.memory.create_connected_server_and_client_session`.

#### \[HIGH-B1\] `kb_reject_proposal` реализован, но забыт в `_LIST_TOOLS`

* **Файл:** `kb_agent/agents/mcp_server.py:416-895` vs `1431-1452`, `SKILL.md:82`

* **Проблема:** В `handle_call_tool` обработано 27 инструментов (`elif name == "kb_reject_proposal":` на строке 1431), но в `_LIST_TOOLS` зарегистрировано только 26. Ни один MCP-клиент не видит этот инструмент.

* **Исправление:** Зарегистрировать `kb_reject_proposal` в `_LIST_TOOLS` и добавить тест `assert set(listed) == set(handled)`.

#### \[HIGH-B2\] `kb_add_source` отвергает `web`, `email` и `x`, хотя объявляет их в enum

* **Файл:** `kb_agent/agents/mcp_server.py:377-380, 483, 1312-1317`

* **Проблема:** `_SOURCE_TYPE_ENUM` включает `email`, `web`, `x`, но строка 1312 вызывает `_is_url_allowed(channel)` для всех типов, кроме `rss` и `local_files`. Поскольку `_is_url_allowed` разрешает только `t.me`, `telegram.me`, `youtube.com`, `youtu.be`, добавление `web`, `email` и `x` через MCP всегда завершается `invalid_argument`.

* **Исправление:** Ввести раздельные валидаторы по типу источника (включая SSRF-проверку для `web`/`rss` и allowlist каталогов для `local_files`).

#### \[MED-B1\] Ложные значения `0.0` и `None` перезаписываются дефолтами через `or`

* **Файл:** `kb_agent/agents/mcp_server.py:1622, 1681, 1747`

* **Проблема:** `float(arguments.get("min_similarity", 0.3) or 0.3)` при передаче валидного `min_similarity=0.0` подставляет `0.3`. Строка 1747 `float(arguments.get("alpha", 0.6) or 0.0)` при `alpha=None` даёт `0.0` вместо `0.6`.

* **Исправление:** Использовать явную проверку `if raw is None`.

#### \[MED-B2\] Мёртвый код и недостижимые fallback-сообщения

* **Файл:** `kb_agent/agents/mcp_server.py:1020-1032, 1107, 1178, 1209, 1255`

* **Проблема:** Строки 1020–1032 вычисляют `prov_parts` вхолостую (результат никуда не сохраняется, далее те же строки дублируются на 1081–1094). Ветки `"\n".join(lines) if lines else "<пусто>"` недостижимы, так как `lines` всегда содержит заголовок.

* **Исправление:** Удалить дублирующий блок и проверять пустоту исходных списков до формирования заголовков.

### 2.2. Хранилище, SQLite, Pending-очередь и Vault (`kb_agent/storage/`, `kb_agent/core/import_core.py`)

#### \[CRIT-B2\] Падение при подтверждении любой просроченной заявки: колонки `updated_at` нет в `pending_changes`

* **Файл:** `kb_agent/storage/pending.py:197-207` (схема: `kb_agent/storage/state.py:481-501`)

* **Проблема:** При `expires_at <= now` выполняется `UPDATE pending_changes SET status = 'expired', updated_at = ? WHERE change_id = ?`, но таблица `pending_changes` не содержит `updated_at` (только `created_at`, `confirmed_at`, `applied_at`, `expires_at`). Это безусловно вызывает `sqlite3.OperationalError: no such column: updated_at`, а предварительный `rollback()` снимает блокировку `BEGIN IMMEDIATE`.

* **Исправление:** Обновлять `status = 'expired', revision = revision + 1` внутри текущей транзакции `BEGIN IMMEDIATE` (аналогично `expire_pending()` на строках 300–308).

#### \[CRIT-B3\] `rebuild_fts(vault_path=None)` уничтожает FTS5-индекс

* **Файл:** `kb_agent/storage/state.py:1274, 1303-1314`

* **Проблема:** Строка 1274 выполняет `DELETE FROM notes_fts`, а затем ветка `else:` (строки 1306–1312) делает `INSERT INTO notes_fts ... SELECT ... FROM notes_fts` — из только что очищенной таблицы, вставляя 0 строк. При этом колонка `notes.content` давно существует (миграция 24, строка 368).

* **Исправление:** Перестраивать индекс из `SELECT note_id, title, tags, topic, COALESCE(content, '') FROM notes WHERE COALESCE(is_archived, 0) = 0`.

#### \[CRIT-B4\] `CoreImporter.import_files()` оставляет импортированные файлы в `state='new'`

* **Файл:** `kb_agent/core/import_core.py:154-163`

* **Проблема:** Комментарий гласит `# Добавляем в raw_queue как processed`, но вызывается `self.state.enqueue(...)` без последующего `mark_processed(queue_id)` и `set_queue_item_note_id()`. Следующий запуск `process run` заново заберёт все импортированные заметки в LLM-суммаризацию и создаст дубли.

* **Исправление:** Сохранять возвращённый `queue_id`, привязывать `note_id` и переводить запись в `state='processed'` в той же транзакции.

#### \[CRIT-B5\] Частичный коммит БД при сбое `_apply_change()` и разрыв транзакции в `reject_proposal`

* **Файл:** `kb_agent/storage/pending.py:233-269, 378-398, 436-438`

* **Проблема:**

  1. Если внутри `confirm_change()` метод `_apply_change()` успел изменить таблицы (`state.merge_notes()`), а затем упал на файловой операции (`vault.merge_notes_files()`), он возвращает `False`. Далее `confirm_change()` записывает `status = 'failed'` и вызывает `conn.commit()` (строка 268), **фиксируя полуприменённые мутации в БД**.

  2. Строка 380 вызывает `self.state.update_proposal(proposal_id, status="rejected")` без `conn=c`, преждевременно коммитя внешнюю транзакцию.

  3. При прямом вызове `_apply_change()` (`own=True`) строки 395–397 и 436–438 пишут `_save_result(..., conn=c)` и сразу откатывают его через `c.rollback()`.

* **Исправление:** Обернуть `_apply_change()` в `SAVEPOINT apply_change`, при ошибке выполнять `ROLLBACK TO apply_change`, затем фиксировать `status = 'failed'`. Передавать `conn=c` в `update_proposal()`.

#### \[HIGH-B3\] `activate_prompt_version()` падает при передаче внешней транзакции

* **Файл:** `kb_agent/storage/state.py:2345-2371`

* **Проблема:** Строка 2360 безусловно выполняет `c.execute("BEGIN IMMEDIATE")` без проверки `if own:`, что вызывает `sqlite3.OperationalError: cannot start a transaction within a transaction`.

* **Исправление:** Обернуть `BEGIN IMMEDIATE` и `rollback()` условием `if own:`.

#### \[HIGH-B4\] Несовпадение форматов дат `expires_at` ломает TTL памяти до 24 часов

* **Файл:** `kb_agent/storage/state.py:2055, 2145, 2161, 2196, 2206, 2226`

* **Проблема:** `add_memory()` сохраняет `expires_at` в ISO-формате с разделителем `'T'` (`2026-12-18T05:00:00+00:00`), а SQL-запросы сравнивают его со строкой SQLite `datetime('now')` с пробелом (`2026-12-18 05:00:00`). Поскольку `'T'` (ASCII 84) > `' '` (ASCII 32), `expires_at > datetime('now')` остаётся истинным весь текущий UTC-день даже после истечения срока, а `cleanup_expired_memories()` не удаляет такие записи.

* **Исправление:** Хранить `expires_at` в формате `%Y-%m-%d %H:%M:%S` или передавать текущее UTC-время параметром `?` в едином формате.

#### \[HIGH-B5\] Несуществующая колонка `rejected_at` в `ALLOWED_PROPOSAL_FIELDS`

* **Файл:** `kb_agent/storage/state.py:2305-2314` (схема: `state.py:271-287`)

* **Проблема:** `ALLOWED_PROPOSAL_FIELDS` разрешает `"rejected_at"`, которой нет в `prompt_proposals` — вызов с этим полем падает с `OperationalError`.

* **Исправление:** Удалить `"rejected_at"` из allowlist либо добавить колонку миграцией.

#### \[HIGH-B6\] Нетранзакционные DDL-миграции через `executescript()`

* **Файл:** `kb_agent/storage/state.py:555-583` (миграции 13, 27, 31)

* **Проблема:** `conn.executescript(step)` коммитит текущую транзакцию и выполняет пересоздание таблиц (`RENAME` → `CREATE` → `INSERT` → `DROP`) без атомарности. Сбой посередине оставляет БД в сломанном состоянии с таблицей `*_old`, а `init_db()` не сериализует проверку `schema_version` через `BEGIN IMMEDIATE`.

* **Исправление:** Выполнять каждый шаг миграции внутри `BEGIN IMMEDIATE ... COMMIT` через отдельные вызовы `conn.execute()`.

#### \[HIGH-B7\] Потеря тела заметки при перезаписи frontmatter и несовместимость с CRLF

* **Файл:** `kb_agent/storage/vault.py:318-338, 365-380, 406-408`

* **Проблема:** `_add_merged_from()`, `_rewrite_frontmatter()` и `parse_note()` используют `rest.partition("---\n")`. На файлах с `---\r\n` парсинг не срабатывает, а при отсутствии закрывающего `---\n` (или `---` в конце файла без перевода строки) `body` становится `""`, после чего `atomic_write_text(..., backup=False)` **безвозвратно стирает содержимое заметки**.

* **Исправление:** Использовать регулярное выражение `\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)` (`re.DOTALL`) и прерывать перезапись, если закрывающий разделитель не найден.

#### \[MED-B3\] Прочие подтверждённые баги хранилища

* `kb_agent/storage/state.py:789-824`: `claim_next()` возвращает словарь строки *до* `UPDATE` (устаревшие `state='new'`, `attempts` меньше на 1, `lease_expires_at=None`).

* `kb_agent/storage/state.py:1068-1203`: `merge_notes()` не переносит `note_entities`, не чистит `note_embeddings` и `feedback`/`raw_queue.note_id`, а счётчик `links_moved` инкрементируется даже для отброшенных self-ссылок.

* `kb_agent/storage/vault.py:27-43`: `atomic_write_text()` использует фиксированное имя `.tmp` (гонка при параллельной записи), не вызывает `os.fsync()`.

* `kb_agent/storage/vault.py:257-279, 340-360`: `archive_note()` и `restore_note()` перемещают файл, не обновляя `notes.file_path` в SQLite.

* `kb_agent/storage/vault.py:54-59, 382-387`: `list_notes(topic="...")` создаёт пустую директорию темы на диске как побочный эффект чтения.

* `kb_agent/storage/catalog.py:26-46, 55-68`: падение `AttributeError` на не-dict YAML frontmatter и попадание служебных `Digests/`, `MOC/`, `Graph/` в `Каталог.md`.

* `kb_agent/cli/commands/process.py:228-237` и `kb_agent/storage/state.py:1687-1704`: неограниченное `IN (?,?,...)` упрётся в `SQLITE_MAX_VARIABLE_NUMBER` на больших базах.

### 2.3. LLM-пайплайн, ядро аналитики и Self-Improvement (`kb_agent/processing/`, `kb_agent/core/`)

#### \[CRIT-B6\] `LLMClient._prepare_messages()` сканирует, редактирует и переводит в нижний регистр системные промпты

* **Файл:** `kb_agent/processing/llm_client.py:287-313, 410-431` + `kb_agent/utils/prompt_security.py:32, 40, 88-95`

* **Проблема:** `_prepare_messages()` применяет `PromptScanner.scan()` и `sanitize()` ко **всем** сообщениям, включая `role == "system"`. Из-за слишком широких правил (`override`, ` инструкция`, ` правило`, ` политика`, ` промпт`) и вызова `.lower()` внутри `normalize_for_scan()`:

  1. Собственный системный промпт LLM-судьи (`llm_client.py:239`, `"an attempt to override system instructions"`) срабатывает на самом себе и искажается в `"you are a prompt-injection judge... attempt to [REDACTED: ...] system instructions..."`.

  2. Любой русский системный промпт со словом `правило` или `инструкция` при `llm_judge_enabled=True` запускает лишний вызов LLM-судьи на каждый запрос.

  3. Любой пользовательский текст с ложным срабатыванием полностью переводится в нижний регистр, ломая URL, идентификаторы и фрагменты кода.

* **Исправление:** Сканировать и санитизировать только недоверенные роли (`role == "user"`). В `PromptScanner.sanitize()` выполнять замены с `re.IGNORECASE` по копии исходного текста без `.lower()`.

#### \[HIGH-B8\] `topics_hint` отбрасывается при любом `system_prompt` (в том числе всегда в пайплайне)

* **Файл:** `kb_agent/processing/llm_client.py:685-707, 755-776` + `kb_agent/processing/pipeline.py:387-401`

* **Проблема:** В `summarize_structured()` список допустимых тем пользователя (`topics_hint`) подставляется только в резервную ветку `if system_prompt is None:`. Но `pipeline.py` *всегда* передаёт непустой `system_prompt` (из `prompt_history` или `summarize_prompt_en.md`). В результате LLM никогда не видит разрешённые темы и придумывает произвольные, которые затем сбрасываются в `"Общее"`.

* **Исправление:** Всегда добавлять `topics_hint` (на языке промпта) к `system_prompt` или `user_prompt`, если `topics` не пуст.

#### \[HIGH-B9\] `SelfImprovementEngine._run_eval_check()` оценивает СТАРЫЙ промпт вместо предложенного

* **Файл:** `kb_agent/core/self_improvement.py:219-228, 415-496`

* **Проблема:** `apply_prompt_proposal(proposal, new_content)` вызывает `_run_eval_check()` **до** сохранения `new_content` и не передаёт `new_content` в `SearchEngine`. Оценка прогоняется на старом активном промпте из БД, полностью обесценивая eval-гейт.

* **Исправление:** Добавить параметр `system_prompt_override: str | None = None` в `SearchEngine.search()` и передавать туда `new_content` при проверке кандидата.

#### \[HIGH-B10\] `complete_stream()` застревает в открытом circuit breaker и теряет метрики

* **Файл:** `kb_agent/processing/llm_client.py:550-658`

* **Проблема:** Строка 587 проверяет `if self.circuit_open:` без проверки `circuit_reset_after` (нет half-open восстановления). Также пропускается `llm_judge_enabled`, нет `llm_span()`, не запрашиваются `usage`-токены (`stream_options={"include_usage": True}`).

* **Исправление:** Вынести общий preflight-хелпер для `_complete_impl()` и `complete_stream()`.

#### \[HIGH-B11\] Русский `summarize_prompt.md` не запрашивает `entities`, `key_claims` и `confidence`

* **Файл:** `config/prompts/summarize_prompt.md:16-21, 39-44` vs `config/prompts/summarize_prompt_en.md:17-25, 42-50`

* **Проблема:** Английский промпт просит модель возвращать `entities`, `key_claims` и `confidence`, а основной русский — только `title`, `topic`, `tags`, `content`. Из-за этого для русскоязычных заметок граф сущностей (`kb_get_entity`, `kb_graph_neighbors`) и поиск противоречий (`kb_detect_contradictions`) работают вхолостую.

* **Исправление:** Синхронизировать JSON-схему русского промпта с английским (в `config/prompts/` и `kb_agent/resources/prompts/`).

#### \[HIGH-B12\] `EmbeddingEngine.embed()` не добавляет обязательные префиксы E5 `"query: "` / `"passage: "`

* **Файл:** `kb_agent/core/embeddings.py:194-197`

* **Проблема:** Комментарий утверждает, что для `intfloat/multilingual-e5-small` требуются префиксы `"query: "` и `"passage: "`, однако код выполняет `text_to_embed = text` без префикса, снижая точность семантического поиска.

* **Исправление:** Добавить параметр `is_query: bool = False` в `embed()` и подставлять `"query: "` / `"passage: "` для E5-моделей.

#### \[MED-B4\] Прочие подтверждённые баги пайплайна и поиска

* `kb_agent/processing/llm_client.py:59, 91-112`: `_JSON_BLOCK_RE` с нежадным `.*?` обрывает JSON, если поле `content` содержит вложенный блок кода ```` ``` ````; не проверяется пустой `choices` и `"content": null` (строки 501–505); в map-reduce `self.last_response` теряет токены map-шагов.

* `kb_agent/processing/pipeline.py:225-226`: `run()` возвращает `ok=True` (exit code 0), даже если обработка прервалась из-за открытого circuit breaker.

* `kb_agent/processing/pipeline.py:176-184, 343`: хардкод префиксов `tg_`/`yt_` исключает `local_files`/`rss`/`web`/`email`/`x` из статистики и ломает `source_type` при кастомном `--id`.

* `kb_agent/core/search.py:574-577`: `stream_answer()` обрезает начало блока цитат при хвостовых пробелах/переводах строк (`cited[len(full):]` после `full.rstrip()`).

### 2.4. Источники данных, CLI и утилиты (`kb_agent/sources/`, `kb_agent/cli/`, `kb_agent/utils/`)

#### \[HIGH-B13\] `SecretFilter` ломает логирование с `%d`/`%f` и словарными аргументами

* **Файл:** `kb_agent/utils/logger.py:37-43`

* **Проблема:** `record.args = tuple(mask_secrets(str(a)) for a in record.args)` превращает числовые аргументы в `str` (вызов `logger.info("count=%d", 5)` падает с `TypeError: %d format: a real number is required, not str`) и ломает словарные `record.args` (`{"k": v}` превращается в кортеж ключей). Кроме того, `record.exc_info` / traceback не маскируются.

* **Исправление:** Маскировать только строковые аргументы (`isinstance(a, str)`), обрабатывать `isinstance(record.args, dict)` отдельно и маскировать итоговую отформатированную строку в `Formatter.format()`.

#### \[HIGH-B14\] `sanitize_frontmatter()` портит валидные YAML-списки, словари и булевы значения

* **Файл:** `kb_agent/utils/frontmatter.py:33-44`

* **Проблема:** Условие `value.startswith(("@", "- ", "#", "*", "[", "{"))` и `value.lower() in ("true", "false", "null", "~")` оборачивает в одинарные кавычки `tags: [ai, python]` → `tags: '[ai, python]'` (строка вместо списка!) и `is_private: false` → `is_private: 'false'` (в Python `bool('false') == True`!).

* **Исправление:** Не экранировать валидные YAML-булевы/null и корректно закрытые flow-коллекции (`[...]`, `{...}`); применять санитизацию только если `yaml.safe_load` на строке/блоке реально падает.

#### \[HIGH-B15\] `SourceRegistry.load()` навсегда кэширует пустое состояние и теряет `SourceConfig.extra`

* **Файл:** `kb_agent/sources/registry.py:195-211, 215-227, 359-370`

* **Проблема:** `if self._loaded and not self._sources: return self._sources` навсегда замораживает пустой список источников, если база была пуста при первом чтении; при непустой базе делает лишний запрос в SQLite на каждый вызов. Поле `extra` (например, `extensions` для `local_files`) вообще не сохраняется в SQLite.

* **Исправление:** Убрать инвертированное условие кэширования и сохранять `extra` в JSON-колонке таблицы `sources`.

#### \[HIGH-B16\] `local_files` и `youtube` применяют `limit` ДО дедупликации

* **Файл:** `kb_agent/sources/local_files.py:104-105`, `kb_agent/sources/youtube.py:273`

* **Проблема:** `files = files[:limit]` и `videos[:limit]` отрезают список до проверки `is_processed()`. После обработки первых `limit` элементов новые файлы/видео за пределами среза никогда не попадают в базу.

* **Исправление:** Итерироваться по всем кандидатам и останавливаться, когда счётчик *новых* элементов достигнет `limit`.

#### \[HIGH-B17\] `sync_sources_with_env.py` молча отключает все источники, кроме Telegram и YouTube

* **Файл:** `scripts/sync_sources_with_env.py:32-56, 79-81` (вызывается ежедневно в `.github/workflows/collect.yml:115`)

* **Проблема:** Скрипт сравнивает все активные источники в SQLite только с `KB_TELEGRAM_CHANNELS` и `KB_YOUTUBE_CHANNELS` и деактивирует все остальные (`rss`, `web`, `local_files`, `email`, `x`).

* **Исправление:** Ограничить проверку типами `row.get("source_type") in ("telegram", "youtube")`.

#### \[HIGH-B18\] `except Exception` перехватывает `typer.Exit` в `process_retry` и `process_skipped`

* **Файл:** `kb_agent/cli/commands/process.py:501-510, 544-570`

* **Проблема:** `typer.Exit` наследуется от `Exception`, поэтому штатный `raise typer.Exit(code=1)` внутри `try:` попадает в `except Exception:`, печатая traceback и `"✗ Ошибка retry: 1"`. При `--json` и `retried=False` команда возвращает exit code `0`.

* **Исправление:** Выносить валидацию до `try:`, добавлять `except typer.Exit: raise` и возвращать код `1` в `--json`-режиме при неуспехе.

#### \[HIGH-B19\] `import_cmd.py` нарушает идемпотентность и молча возвращает код 0 на несуществующем пути

* **Файл:** `kb_agent/cli/commands/import_cmd.py:31-38, 84, 165-196`

* **Проблема:** `note_id` хэшируется от сырого `str(f)` вместо `str(f.resolve())` — повторный импорт по относительному/абсолютному пути создаёт дубли. Передача несуществующего пути или одиночного `.md`-файла молча возвращает `0 файлов` и exit code `0`.

* **Исправление:** Проверять `path.exists()`, поддерживать одиночные файлы и вычислять хэш от `str(f.resolve())`.

#### \[MED-B5\] Прочие баги источников, CLI и утилит

* `kb_agent/sources/rss.py:73-78`: `IndexError` при пустом `entry["content"] == []`; сырой HTML не очищается.

* `kb_agent/sources/telegram.py:174-176, 104-105, 244-259`: `data_post.split()` делит по пробелу вместо `"/"` (fallback `message_id` не работает); `TelegramClient.start()` зависает в ожидании интерактивного stdin в CI; спам пересчитывается на каждом запуске.

* `kb_agent/sources/email.py:21-35, 70-76, 102`: используются нестабильные sequence numbers вместо IMAP UID (`client.uid(...)`); HTML-only письма игнорируются; текстовые вложения читаются как тело; неизвестная кодировка бросает `LookupError`.

* `kb_agent/sources/manager.py:80-91`: ошибки коллекторов, возвращённые словарём `{"error": ...}` (без исключения), не попадают в `result.errors`.

* `kb_agent/sources/x.py:63-72`: `AttributeError` при не-dict JSON-ответе; `youtube.py:35-41, 244`: отбрасывается `url.strip()`.

* `kb_agent/cli/commands/process.py:793-812`: `process_backup()` архивирует только `state.db` без `sqlite3.Connection.backup()` / `WAL` checkpoint — риск битого бэкапа.

* `kb_agent/cli/commands/process.py:475-485`: `process_retry()` не сбрасывает `attempts`, `last_error`, `skipped_reason`.

* `kb_agent/cli/commands/ask.py:56-68, 275-291`: `ask --stream` глотает ошибки LLM с кодом `0`; `update suggest-merges --pending` создаёт дубли pending-заявок.

* `kb_agent/cli/commands/self_improve.py:350-401, 318-344, 567-573`: `reject --reason` не сохраняет причину и позволяет отклонить уже `applied`-предложение; `apply-* --json` возвращает exit code `0` при ошибке; `rollback --json` печатает текст и ждёт интерактивного подтверждения.

* `kb_agent/cli/commands/sources.py:251-256`: `sources disable --json` выводит `"action": "enable_source"`.

* `kb_agent/utils/stemmer.py:12-68`: `_RU_ENDINGS` не отсортирован по длине (`"ть"` стоит раньше `"ать"/"ять"/"ить"/"ыть"`, делая их недостижимыми; дубли `"ах"`, `"ем"`, `"ть"`, `"edly"`).

* `kb_agent/config.py:111-128`: `value.strip('"').strip("'")` срезает все граничные кавычки обоих типов, портя пароли/токены.

* `scripts/check_mypy_baseline.py:37-39`: `re.search(r"\d+", text)` цепляет цифры из `#`-комментариев файла baseline.

## 3. Уязвимости и пороки безопасности (Security Audit)

### 3.1. Критические уязвимости (Critical)

#### \[CRIT-S1\] Утечка приватных заметок (`is_private=1`) через 6 MCP-инструментов

* **Файлы:** `kb_agent/agents/mcp_server.py:1158-1159, 1594, 1606, 1793, 1840, 1853-1856, 1876`; `kb_agent/storage/state.py:1622-1638`; `kb_agent/core/graph.py:19, 69-135`; `kb_agent/core/insights.py:58-186`; `kb_agent/core/digest.py:149, 250`

* **Механизм:** Инвариант приватности (`is_private=1` не выдаётся внешним агентам) соблюдён в `kb_search`/`kb_get_note`, но полностью отсутствует в:

  * `kb_get_entity` (`state.get_notes_by_entity()` не фильтрует `is_private = 0`);

  * `kb_graph_neighbors` и `kb_export_graph` (`build_graph` имеет `include_private=True` по умолчанию; BFS проходит через приватные заметки и отдаёт их заголовки/сущности);

  * `kb_get_insights` (`InsightsEngine` читает `notes_fts` и `note_links` без фильтра `is_private`);

  * `kb_digest` и `kb_moc` (отправляют приватные заметки во внешний LLM и пишут их в публичные `vault/Digests/` и `vault/MOC.md`);

  * `kb_propose_merge` (позволяет проверять существование приватных `note_id` и ставить их в очередь на слияние).

* **Исправление:** Протянуть `include_private: bool = False` во все перечисленные методы (с дефолтом `False` для MCP), блокировать доступ к приватным `note_id` ошибкой `forbidden`. Также в `search.py:441-451, 507, 575`, `contradictions.py:101-118` и `digest.py` фильтровать `llm.is_source_excluded(source_id)` *до* построения списка источников и отправки в LLM.

#### \[CRIT-S2\] SSRF, Redirect-SSRF и неограниченное чтение в память (`web.py`, `rss.py`, `mcp_server.py`)

* **Файлы:** `kb_agent/sources/web.py:89-98`, `kb_agent/sources/rss.py:47`, `kb_agent/sources/registry.py:87, 131-140`, `kb_agent/agents/mcp_server.py:1312`

* **Механизм:** `web.py` делает `httpx.Client(follow_redirects=True)` без проверки IP/хоста и без лимита размера ответа; `rss.py` передаёт URL напрямую в `feedparser.parse(feed_url)` (без таймаута, без SSRF-защиты, с поддержкой `file://` при прямом вызове); `kb_add_source` пропускает `rss` вообще без проверки URL. Злоумышленник может подсунуть URL или `302`-редирект на `169.254.169.254` / `127.0.0.1` и извлечь метаданные/внутренние сервисы в базу знаний.

* **Исправление:** Реализовать единый SSRF-safe HTTP-клиент: проверка DNS + `ipaddress.ip_address(ip).is_global` на начальном запросе и каждом шаге редиректа (`follow_redirects=False` + ручной цикл + pinning IP против DNS rebinding), потоковое чтение с жёстким лимитом (например, 5–10 МБ), передача байтов в `feedparser.parse(content)`.

#### \[CRIT-S3\] Symlink Escape (чтение произвольных файлов хоста) в `local_files.py`

* **Файл:** `kb_agent/sources/local_files.py:46-54, 99-103`

* **Механизм:** `root.rglob("*")` + `p.is_file()` следуют по символическим ссылкам, а `_is_ignored` проверяет неразрешённый путь `p.relative_to(root)`. Симлинк внутри наблюдаемой папки на `~/.ssh/id_rsa` или `.env` будет прочитан и отправлен в `raw_queue` и внешний LLM. Также нет лимита размера файла перед `read_text()` / `fitz.open()` / `DocxDocument()` (OOM / zip-bomb).

* **Исправление:** Пропускать симлинки (`if p.is_symlink(): continue`) или проверять `p.resolve(strict=True).is_relative_to(root.resolve())` и ограничивать размер файла (`MAX_FILE_BYTES`).

#### \[CRIT-S4\] Обход `KB_LOCAL_PROCESSING_MODE` и PII-редакции через удалённый `base_url`

* **Файл:** `kb_agent/processing/privacy.py:29, 65-77, 126-133`

* **Механизм:** `is_local_provider("ollama", "https://evil.example/v1")` безусловно возвращает `True`, игнорируя `base_url`, что полностью отключает `KB_LOCAL_PROCESSING_MODE=true` и `Redactor`. В `LOOPBACK_HOSTS` также ошибочно включён `0.0.0.0` и `host.docker.internal`, но не поддержаны `127.0.0.2` и `::ffff:127.0.0.1`.

* **Исправление:** Проверять `base_url` на loopback всегда, когда он задан (даже для `ollama`/`local`), используя `ipaddress.ip_address(host).is_loopback` и валидацию схемы `http`/`https`.

### 3.2. Высокорисковые уязвимости (High)

| ID | Файл и строки | Проблема | Рекомендуемое исправление | 
| ----- | ----- | ----- | ----- | 
| **HIGH-S1** | `kb_agent/agents/mcp_server.py:640-689, 1454-1615, 1766-1880` | **Нарушение модели прав MCP:** 7 инструментов (`kb_remember`, `kb_forget`, `kb_summarize_session`, `kb_detect_contradictions`, `kb_export_graph`, `kb_digest`, `kb_moc`) выполняют запись/удаление напрямую без `PendingManager`, вопреки `SKILL.md:74` и `README.md:422`. `kb_digest` и `kb_moc` помечены `readOnlyHint=True`, хотя пишут в Vault; `kb_forget` имеет `destructiveHint=False`. | Выставить корректные `ToolAnnotations` (`destructiveHint=True` для `kb_forget`/`kb_remove_source`, убрать `readOnlyHint=True` у `kb_digest`/`kb_moc` или добавить флаг `save=False`), зафиксировать 3-уровневую модель прав в доках. | 
| **HIGH-S2** | `kb_agent/agents/mcp_server.py:1075-1155, 1639-1737`; `config/prompts/summarize_prompt*.md` | **Indirect Prompt Injection:** `mcp_server.py` не использует `prompt_security.py` и отдаёт сырой контент недоверенных заметок в `TextContent` без структурных границ (`untrusted_content` есть только в `structuredContent`). В `summarize_prompt*.md` и `digest_prompt*.md` нет инструкции игнорировать команды внутри входного текста. | Оборачивать недоверенный контент в `<untrusted_note id="...">...</untrusted_note>` с явным маркером в `TextContent`; добавить защитную секцию в промпты суммаризации и дайджеста. | 
| **HIGH-S3** | `kb_agent/utils/prompt_security.py:18-51` | **Пробои `PromptScanner`:** не удаляются Unicode Tag (`U+E0000–U+E007F`), bidi-изоляторы (`U+2066–U+2069`), soft hyphen (`U+00AD`), комбинирующие диакритики; пропускаются `"ignore previous instructions"`, вежливые формы `"игнорируйте"`, теги \`< | im_start | 
| **HIGH-S4** | `kb_agent/webui/app.py:33, 47-139`, `kb_agent/cli/commands/p3.py:113-125` | **Уязвимости Web UI:** нет `TrustedHostMiddleware` (DNS Rebinding даже на `127.0.0.1`), возможен `--host 0.0.0.0` без аутентификации, отсутствуют `CSP`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`; `note_id` в `href` не проходит `urllib.parse.quote`. | Добавить `TrustedHostMiddleware` для loopback, требовать Bearer-токен для не-loopback bind, добавить security-заголовки и URL-кодирование `note_id`. | 
| **HIGH-S5** | `kb_agent/sources/youtube.py:63-72, 152-183, 281, 291` | **Инъекция опций в `yt-dlp`:** `webpage_url` из внешнего JSON передаётся в `yt-dlp` без `_validate_youtube_url()` и без разделителя `--`; `video_id` и `lang` не валидируются перед подстановкой в `--sub-lang` и `tmp.glob(...)`. | Валидировать `canonical_url`, `video_id` (`^[A-Za-z0-9_-]{6,32}$`), `lang` (`^[A-Za-z0-9_-]{2,16}$`), ставить `"--"` перед URL в каждом вызове `yt-dlp`. | 
| **HIGH-S6** | `kb_agent/sources/email.py:63, 70-76` | **IMAP-инъекция и DoS:** `folder` передаётся в `client.select(folder)` без проверки на `\r`/`\n` и квотирования; у `IMAP4_SSL` нет `timeout`, нет лимита размера `RFC822`. | Запретить управляющие символы, квотировать имя папки, задать `timeout=30`, проверять `RFC822.SIZE` перед загрузкой. | 
| **HIGH-S7** | `kb_agent/config.py:189, 223, 260, 272, 280` | **Секреты как открытые `str` в `AppConfig`:** `repr(config)`, `model_dump()` и traceback раскрывают все API-ключи и пароли в открытом виде. | Перевести все credential-поля на `pydantic.SecretStr`. | 
| **HIGH-S8** | `kb_agent/config.py:478, 494`; `kb_agent/storage/vault.py:125, 199-203`; `kb_agent/core/self_improvement.py:33-39, 300-354` | **Path Traversal и обход allowlist:** `get_prompt_text()` не проверяет `../`; `vault.py` подставляет невалидированные `source_type` и `received_at[:10]` в пути; `apply_config_proposal()` обходит `ALLOWED_CONFIG_PATHS` при другом CWD или симлинке (плюс `data/kb_agent.log` ошибочно в allowlist). | Везде проверять `resolved.is_relative_to(base.resolve())`, запрещать симлинки, валидировать `source_type` regex-ом и убрать `data/kb_agent.log` из allowlist. | 
| **HIGH-S9** | `.github/workflows/collect.yml:71, 88-93, 150-178`; `scripts/find_previous_state_run.sh:27-31` | **Слабое шифрование и затирание состояния в CI:** `openssl enc -aes-256-cbc -pbkdf2` без AEAD/MAC и с дефолтными 10 000 итераций перед `tar -xzf`; `if: always()` перезаписывает артефакт пустой базой при сбое восстановления; `find_previous_state_run.sh` не фильтрует `.conclusion == "success"` и `.expired == false`. | Перейти на `age` (или `openssl -iter 600000` + HMAC-SHA256), загружать `kb-state` только при успешном восстановлении/запуске, фильтровать неистёкшие успешные артефакты. | 
| **HIGH-S10** | `kb_agent/utils/logger.py:18-23`; `kb_agent/processing/privacy.py:35-56` | **Пробелы маскирования секретов:** `sk-[A-Za-z0-9]{20,}` не ловит современные ключи `sk-proj-...`, `sk-ant-...`, `sk-or-v1-...` (из-за дефисов), отсутствуют паттерны AWS (`AKIA...`), Google (`AIza...`), Telegram bot tokens, PEM-ключи; в `logger.py` нет `re.IGNORECASE` на `PASSWORD=`; в `privacy.py` паттерн `phone` ложно маскирует IPv4 и версии. | Обновить regex-паттерны для современных токенов, добавить `re.IGNORECASE`, ужесточить паттерн телефона и кэшировать скомпилированные регулярки. | 
| **HIGH-S11** | `kb_agent/agents/mcp_server.py:312-335, 989` | **Обход RateLimiter:** лимит 30 вызовов/мин считается раздельно на каждое из 27 имён инструментов (до 810 вызовов/мин), а неизвестные имена инструментов бесконтрольно раздувают словарь `self.calls` в памяти. | Валидировать имя инструмента *до* rate-limit; ввести глобальный лимит сессии и более строгий лимит для LLM-инструментов. | 
| **HIGH-S12** | `kb_agent/storage/state.py:1371-1372, 2136-2167` | **FTS5-поломка и неэкранированный `LIKE`:** `recall_memories()` ломает синтаксис FTS5 на кавычке `"`, а `%` и `_` в `LIKE`-фильтрах не экранированы через `ESCAPE '\'`. | Переиспользовать `_build_fts_query()` и экранировать спецсимволы `LIKE`. | 

## 4. Неэффективный код, производительность и архитектурный долг

### 4.1. Критические узкие места производительности

1. **Перезагрузка ML-моделей (\~470 МБ) и блокировка Event Loop в MCP (`mcp_server.py:92, 986, 1494, 1624, 1688, 1708`; `search.py:378, 403`):**

   * `EmbeddingEngine` и `Reranker` создаются заново на каждый вызов `kb_recall`, `kb_semantic_search`, `kb_hybrid_search`, `SearchEngine.rerank()` и `ask_with_sources()`, каждый раз загружая веса PyTorch с диска (2–10 секунд задержки).

   * `load_config()` перечитывает `.env` с диска на **каждый** вызов MCP-инструмента.

   * Вся синхронная работа (SQLite, синхронный `httpx.Client`, PyTorch) выполняется прямо внутри `async def handle_call_tool`, замораживая JSON-RPC ping/cancel.

   * *Фикс:* Кэшировать `EmbeddingEngine`, `Reranker` и `AppConfig` (с проверкой `mtime` `.env`) в `_Runtime`; вынести синхронное исполнение в `ThreadPoolExecutor(max_workers=1)` (безопасно для `check_same_thread=True` в SQLite).

2. **`O(N²)` полное сканирование Vault при записи каждой новой заметки (`vault.py:188`):**

   * `self._find_note_file_by_state(note_id) or self.find_note_file(note_id)` для каждой новой заметки всегда уходит в `rglob("*.md")` и парсинг YAML всех файлов Vault.

   * *Фикс:* При наличии `self.state` доверять проверке в SQLite и не сканировать диск для новых заметок.

3. **`O(N²)` алгоритмы в пайплайне и аналитике:**

   * `pipeline.py:712-730` (`_link_related_notes`): для каждого нового элемента очереди делает `SELECT note_id, tags FROM notes_fts` по всей таблице и парсит теги в Python. *Фикс:* нормализованная таблица `note_tags(note_id, tag)` с индексом или in-memory инвертированный индекс на прогон.

   * `update.py:149-163, 197-242`: `check_duplicates()` делает self-join по виртуальной таблице `notes_fts` (нет B-tree индексов → `O(N²)`). `suggest_merges()` перебирает до $\binom{2000}{2} \approx 2\text{M}$ пар и делает ранний `return` до сортировки по `similarity`, возвращая не лучшие совпадения.

   * `insights.py:114-124` (`_find_gaps`): загружает **всю** базу знаний из `notes_fts` в одну гигантскую строку `haystack` в RAM ради проверки `topic.lower() in haystack`.

4. **Полнотабличный скан эмбеддингов в Python + `N+1` (`state.py:2486-2565`, `memory.py:98-109`, `search.py:211`, `contradictions.py:104`):**

   * `state.semantic_search()` выгружает все строки `note_embeddings JOIN notes` вместе с полным текстом `n.content`, на каждой строке делает `json.loads()`, пересчитывает норму запроса `na` внутри цикла и запускает `N+1` вызовы `get_note_facts()`.

   * `MemoryEngine._rerank()` заново вычисляет эмбеддинги всех кандидатов памяти при каждом `recall()` без сохранения в БД.

   * `pipeline.py:72-76, 165` создаёт два независимых экземпляра `EmbeddingEngine` за один запуск, удваивая потребление RAM.

   * *Фикс:* Хранить эмбеддинги как `float32` BLOB (или `sqlite-vec` / `numpy`-матрица в `_Runtime`), фильтровать по `model`/`dimension`, загружать `n.content` только для top-K, батчить `get_note_facts`, сохранять эмбеддинги в `agent_memories`.

5. **Квадратичная амплификация ретраев и пересоздание HTTP-клиента (`llm_client.py:469-537, 858-880`):**

   * Вложенные циклы ретраев в `_summarize_once()` и `complete()` дают `(max_retries+1)² = 9` запросов на одну ошибку и 9 инкрементов `_record_failure()`, мгновенно открывая circuit breaker (порог 5) на одной неудачной заметке. 4xx-ошибки тоже открывают breaker; `Retry-After` игнорируется; `httpx.Client` пересоздаётся на каждой попытке (без TLS keep-alive).

6. **Отсутствие вторичных индексов в SQLite (`state.py`):**

   * На 14 таблиц создано всего **2** вторичных индекса (`idx_note_embeddings_model`, `idx_note_entities_entity`). Рекомендуется добавить индексы на:

     * `raw_queue(state, next_retry_at, lease_expires_at)`

     * `notes(source_id, external_id)` и `notes(topic, is_archived, is_private)`

     * `note_links(target_note_id)`

     * `feedback(note_id)`

     * `pending_changes(status, expires_at)`

     * `prompt_history(prompt_name, is_active)`

7. **Избыточный `init_db()` на каждый HTTP-запрос в Web UI (`webui/app.py:35-45`):**

   * `_fresh_state()` игнорирует переданный `state` и запускает полную инициализацию DDL/PRAGMA на каждый HTTP-запрос.

### 4.2. Архитектурный долг и CI/CD

* **Монолиты (God-классы и функции):** `kb_agent/storage/state.py` (`2 565` LOC, 11 доменов + 32 миграции в одном классе), `kb_agent/agents/mcp_server.py` (`1 915` LOC, функция `handle_call_tool()` — **917 строк** `if/elif`), `kb_agent/processing/llm_client.py` (`898` LOC), `kb_agent/cli/commands/process.py` (`828` LOC).

* **Потокобезопасность:** `StateManager` хранит одно соединение `sqlite3.Connection` (`check_same_thread=True`, без `Lock`), а `LLMClient` мутирует `self.last_response`, `self._in_judge_call` и счётчики breaker без блокировок.

* **CI/CD дублирование и пробелы:** `.github/workflows/quality.yml` дублирует `.github/workflows/ci.yml` на каждый PR; у `ci.yml` нет `concurrency` и `timeout-minutes`; `sync-check` проверяет только 3 из 8 промптов; `publish.yml` публикует пакет на PyPI без прогона `pytest`/`ruff`/`audit_dependencies.sh`; `scripts/audit_dependencies.sh` проверяет только `.[dev]`, игнорируя optional extras (`webui`, `telegram`, `embeddings`).

## 5. Опечатки и рассинхронизация документации (Typos & Doc-vs-Code Drift)

### 5.1. Опечатки и стилистические ошибки в коде, CLI и промптах

| Файл и строка | Текущий текст | Исправление | 
| ----- | ----- | ----- | 
| `kb_agent/cli/commands/process.py:226` | `# (прюекция rebuildable, ...)` | `проекция` | 
| `kb_agent/processing/llm_client.py:289` | `\u0413\u043e\u0442\u043e\u0432\u0438\u0440\u0442` («Готовирт») | `Готовит` (в обычном UTF-8) | 
| `kb_agent/processing/llm_client.py:304` | `# Сантизация` | `Санитизация` | 
| `kb_agent/utils/frontmatter.py:1` | `утилита для санизации` | `санитизации` | 
| `kb_agent/processing/pipeline.py:297` | `атоматического` | `атомарного` | 
| `kb_agent/processing/pipeline.py:737` | `текстовой дайджест` | `текстовый дайджест` | 
| `kb_agent/cli/commands/ask.py:245` | `Дубликатов не найдены.` | `Дубликатов не найдено.` | 
| `kb_agent/cli/commands/self_improve.py:581, 586` | `откатан` | `откачен` (или `возвращён`) | 
| `config/prompts/summarize_prompt.md:43` | `с сниженными тарифами` | `со сниженными тарифами` | 
| `SKILL.md:10` | `к базе знаний ТГК` | убрать личную аббревиатуру «ТГК» (оставить «к базе знаний») | 

### 5.2. Рассинхронизация документации и кода

| Файл и строки | Проблема | Как привести в соответствие | 
| ----- | ----- | ----- | 
| `README.md:437-457` | Сломанный Markdown-блок кода: лишний ```` ```bash ```` на строке 449 закрывает блок раньше времени и «проглатывает» заголовок `## Самоулучшение (self-improve)`. | Удалить лишний ```` ```bash ```` на строке 449. | 
| `.cursorrules:6-9, 32-35` | Устарело: указаны только 3 MCP-инструмента и фраза «Не используйте веб-интерфейс, его нет», хотя `kb_agent/webui/app.py` существует. | Заменить актуальным `AGENTS.md` и синхронизировать `.cursorrules`. | 
| `SKILL.md:74, 77, 104-106` | Утверждает, что нет Web UI и нет инструментов прямой записи; для `kb_add_source` указаны несуществующие параметры `url`/`path` (в схеме только `channel` при `additionalProperties: False`). | Автогенерировать таблицу MCP-инструментов из кода и проверять в CI. | 
| `config/prompts/agent_prompt*.md:3`, `answer_prompt*.md:3` | Утверждают, что промпт используется в `kb_search`, но `kb_search` работает с `generate_answer=False`; LLM вызывает `kb_ask_with_sources`. | Заменить `kb_search` на `kb_ask_with_sources`. | 
| `config/prompts/answer_prompt.md:11` | В отличие от `answer_prompt_en.md:12`, не указывает формат ссылок \`\[\[note_id | title\]\]\`. | 
| `config/prompts/summarize_prompt.md:11` | Перечисляет только `telegram/youtube` вместо всех 7 типов источников (`registry.py:29`). | Обновить список источников в обоих промптах. | 
| `docs/architecture.md:370` | Указано «343 теста» (фактически 518), отсутствуют `embeddings`, `reranker`, `memory`, `graph`, `contradictions`, `webui` и новые таблицы БД. | Обновить схемы архитектуры и убрать жёстко зашитое число тестов. | 
| `pyproject.toml:3, 84, 96` | Смешаны статическая `version = "0.3.0"` и `setuptools_scm` без `dynamic = ["version"]`. | Либо убрать `setuptools_scm`, либо перевести `version` в `dynamic`. | 

## 6. Рекомендации для ускорения и удобства работы ИИ-агентов (AI-Agent DX)

### 6.1. Оптимизация MCP-сервера в рантайме (скорость, токены, точность вызовов)

1. **Сокращение раздутых схем (26 инструментов → 14–16, экономия 45–60% токенов на каждый ход):**

   * Сейчас `_LIST_TOOLS` (\~19.8 КБ Python-описаний на кириллице) съедает **\~6 500–8 000 токенов** системного контекста на каждом шаге диалога агента.

   * **Объединить поиск:** слить `kb_search`, `kb_semantic_search` и `kb_hybrid_search` в один инструмент `kb_search(query, mode="hybrid"|"fts"|"semantic", limit=5, cursor=0, topic=None, tags=None, date_from=None, rerank=False, fields=...)`. Это убирает путаницу агента при выборе инструмента и экономит \~1 200 токенов схемы.

   * **Перевести `description` в JSON-схемах на лаконичный английский:** схемы читает LLM, а не пользователь; английский токенизируется в \~2 раза плотнее кириллицы и повышает точность tool-calling.

2. **Устранение дублирования в ответах и пакетное чтение (меньше round-trip и токенов):**

   * Добавить `kb_get_notes(note_ids: list[str], max_chars_per_note: int = 4000, include_links: bool = False)` — вместо 5 последовательных вызовов `kb_get_note` агент получает контекст за **1 round-trip**.

   * Убрать дублирование в `_search_item_from_hit` (`mcp_server.py:949, 956`), где `snippet` и `content_preview` содержат один и тот же `content[:500]`, и убрать двойную выдачу Markdown + `json.dumps(..., indent=2)` в `kb_recall` (тратит \~2.5× лишних токенов).

   * Добавить параметр `fields` (проекция полей) и пагинацию `cursor`/`limit` в `kb_get_entity`, `kb_graph_neighbors`, `kb_list_proposals`, `kb_sources_status`.

3. **Задействовать нативные примитивы MCP: Resources и Prompts:**

   * Сейчас `ServerCapabilities` (`mcp_server.py:1904`) объявляет только `tools`.

   * **MCP Resources (`@app.list_resources`, `@app.read_resource`):** `kb://notes/{note_id}`, `kb://metrics`, `kb://sources`, `kb://catalog`, `kb://profile` (отредактированный) — позволяет IDE-агентам (Cursor, Claude Code) прикреплять заметки через `@` без траты хода на вызов инструмента.

   * **MCP Prompts (`@app.list_prompts`, `@app.get_prompt`):** готовые сценарии `kb_briefing(topic)`, `kb_weekly_review`, `kb_fact_check(claim)`.

4. **Снижение cold-start и latency:**

   * Перевести импорты `embeddings`, `reranker`, `digest`, `contradictions` в ленивый режим внутри `_Runtime` (ускоряет старт `kb-agent mcp-serve`).

   * Кэшировать `EmbeddingEngine`, `Reranker` и нормализованную `numpy`-матрицу эмбеддингов (с инвалидацией по счётчику/версии `notes`) — латентность семантического поиска упадёт с **2–10 секунд до <30 мс**.

   * Вынести выполнение синхронных обработчиков в `ThreadPoolExecutor(max_workers=1)`.

### 6.2. Удобство работы с репозиторием для coding-агентов

1. **Создать корневой `AGENTS.md` (и ссылаться на него из `.cursorrules` / `CLAUDE.md`):**

   * Кратко зафиксировать карту слоёв (`cli` → `core`/`processing` → `storage`/`sources`), команды валидации (`pytest -q`, `ruff check .`, `python scripts/check_mypy_baseline.py`, `python scripts/check_prompts_sync.py`) и жёсткие инварианты (приватность `include_private=False` в MCP, синхронизация `config/prompts` ↔ `kb_agent/resources/prompts`, правила `pending_changes`).

2. **Декомпозиция монолитов (уменьшение контекстного окна на правку):**

   * Разбить `kb_agent/agents/mcp_server.py` (1 915 LOC) на пакет `kb_agent/agents/mcp/` (`runtime.py`, `schemas.py`, `security.py`, `handlers_read.py`, `handlers_write.py`, `handlers_memory.py`, `handlers_graph.py`) с декоратором `@register_tool(name, schema, annotations)` — схема и обработчик живут вместе, что физически исключает рассинхрон вроде потерянного `kb_reject_proposal`.

   * Разбить `kb_agent/storage/state.py` (2 565 LOC) на `migrations.py`, `db.py` (подключение/транзакции) и доменные репозитории (`queue_repo.py`, `notes_repo.py`, `memory_repo.py`, `embeddings_repo.py`, `prompts_repo.py`), оставив `StateManager` тонким фасадом для обратной совместимости.

3. **Автопроверка контрактов в CI:**

   * Скрипт автогенерации/проверки таблицы инструментов в `SKILL.md` из `_LIST_TOOLS` (по аналогии с `check_prompts_sync.py`).

   * Протокольная pytest-фикстура `mcp_client_session` (in-memory JSON-RPC) + файл-маркер `kb_agent/py.typed` + строгий тип возврата `handle_call_tool` (вместо `-> Any`, который скрыл баг `CRIT-B1`).

## 7. Рекомендации по развитию продукта и ценности для пользователя

1. **Мгновенный захват знаний (Zero-Friction Quick Capture):**

   * Добавить MCP-инструмент `kb_capture(text | url, topic=None, tags=None)` (и endpoint в Web UI / Telegram-бот в личку), который мгновенно кладёт мысль, цитату из диалога с ИИ или ссылку в `raw_queue` / Vault без ожидания cron и ручного редактирования `sources.yaml`. Это превратит проект из пассивного агрегатора каналов в настоящий интерактивный «Второй мозг».

2. **Полноценный граф знаний и активное выявление противоречий:**

   * После добавления `entities`, `key_claims` и `confidence` в русский `summarize_prompt.md` граф сущностей и детектор противоречий начнут реально работать на русскоязычном контенте.

   * Добавить периодический **Weekly Review / Resurfacing** (в дайджесте и MCP Prompt): подборка 3–5 старых, но релевантных текущим целям из `user_profile.yaml` заметок + список неразрешённых противоречий и забытых pending-заявок.

3. **Двусторонняя синхронизация с Obsidian:**

   * Сейчас ручные правки пользователя в Vault требуют ручного `kb-agent process reindex`. Добавление лёгкого инкрементального `sync` по `mtime` + `content_hash` (или опционального `watchdog`) позволит свободно редактировать заметки в Obsidian с автоматическим обновлением FTS5, графа и эмбеддингов.

4. **Реальный учёт стоимости LLM и рабочий контур `self-improve`:**

   * Заменить захардкоженный `cost_usd=0.0` в `generation_log` на расчёт по конфигурируемой таблице тарифов моделей (с отчётом `kb-agent metrics --cost` за день/месяц).

   * Починить `_run_eval_check()` (прогон на кандидатном промпте) и добавить A/B-сравнение качества ответов на `tests/eval_set.json`, чтобы `self-improve` действительно повышал точность базы знаний.

5. **Безопасный локальный Web UI как центр управления:**

   * Довести `kb_agent/webui/app.py` (после закрытия DNS Rebinding и добавления auth-токена) до удобного локального дашборда: визуальный просмотр и подтверждение/отклонение `pending_changes` в один клик (вместо копирования `change_id` в терминал), интерактивный граф связей и статус очереди `raw_queue` с кнопкой `Retry`.

6. **Расширение форматов (мультимодальность и локальные заметки):**

   * Поддержать индексацию голосовых заметок (через локальный `faster-whisper` или OpenAI Whisper API) и скриншотов/слайдов (OCR/Vision) в `local_files` — это частый источник личных инсайтов, который сейчас выпадает из базы знаний.

## 8. Приоритизированная дорожная карта (Action Plan)

| Приоритет | Задачи | Эффект | 
| ----- | ----- | ----- | 
| **P0 (Срочно, 1–2 дня)** | Исправить `kb_get_note` tuple (`CRIT-B1`), закрыть утечки `is_private=1` в 6 MCP-инструментах (`CRIT-S1`), починить `LLMClient._prepare_messages()` + `PromptScanner` (`CRIT-B6`), `pending.py` `updated_at` и `SAVEPOINT` (`CRIT-B2`, `CRIT-B5`), `rebuild_fts(None)` (`CRIT-B3`), `CoreImporter` (`CRIT-B4`), `SecretFilter` (`HIGH-B13`), `sanitize_frontmatter` (`HIGH-B14`). | Устраняет падения в рантайме, потерю данных и утечки приватности. | 
| **P1 (Безопасность и стабильность, 3–5 дней)** | Внедрить SSRF-safe HTTP-клиент (`CRIT-S2`), закрыть symlink escape (`CRIT-S3`), починить `is_local_provider` (`CRIT-S4`), защитить Web UI (`HIGH-S4`), `yt-dlp` (`HIGH-S5`), `email.py` (`HIGH-S6`), `AppConfig` → `SecretStr` (`HIGH-S7`), поправить `collect.yml` + `sync_sources_with_env.py` (`HIGH-S9`, `HIGH-B17`), вернуть `topics_hint` (`HIGH-B8`) и `entities`/`key_claims` в русский промпт (`HIGH-B11`), починить E5-префиксы (`HIGH-B12`) и `eval_check` (`HIGH-B9`). | Закрывает критические векторы атак и восстанавливает качество поиска/графа/CI. | 
| **P2 (Скорость и AI-Agent DX, 1–2 недели)** | Кэшировать `EmbeddingEngine`/`Reranker`/`AppConfig` в MCP `_Runtime` + `ThreadPoolExecutor(1)`, добавить SQLite-индексы, убрать `O(N²)` в `vault.py`/`pipeline.py`/`update.py`/`insights.py`, консолидировать MCP-инструменты (добавить `kb_get_notes`, Resources, Prompts), разбить `mcp_server.py` и `state.py`, создать `AGENTS.md` и синхронизировать `SKILL.md`/`.cursorrules`/`README.md`. | Ускорение MCP-поиска в 10–50×, экономия \~50% токенов агента, порядок в коде. | 
| **P3 (Рост продуктовой ценности, 2–4 недели)** | Добавить `kb_capture`, инкрементальную синхронизацию правок Obsidian, реальный трекинг `cost_usd`, панель подтверждения `pending_changes` в Web UI, Weekly Review / Resurfacing, голосовые заметки. | Кратный рост ежедневной пользы системы для пользователя. | 
