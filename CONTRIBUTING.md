# Участие в развитии kb-agent

Мы приветствуем вклад в проект! Это локальный ИИ-агент для персональной базы знаний. Вот как вы можете помочь.

## 🛠️ Как участвовать

### 1. Форк и клонирование

```bash
git clone https://github.com/DenisZakharov2/personal-kb-agent.git
cd personal-kb-agent
```

### 2. Настройка окружения разработки

```bash
# Создать виртуальное окружение
python3 -m venv .venv
source .venv/bin/activate

# Установить пакет в режиме разработки с dev-зависимостями
pip install -e ".[dev]"

# Установить pre-commit хуки (опционально)
pip install ruff
ruff check .
```

### 3. Создание ветки

```bash
git checkout -b feature/ваша-фича
# или
git checkout -b fix/ваш-фикс
```

### 4. Внесение изменений и тестирование

```bash
# Линтинг
ruff check .

# Форматирование
ruff format --check .

# Типизация (CI проверяет baseline: падение при росте числа ошибок)
python scripts/check_mypy_baseline.py

# Синхронность промптов (config/prompts ↔ kb_agent/resources/prompts)
python scripts/check_prompts_sync.py

# Синхронность версий (pyproject ↔ SKILL.md ↔ CHANGELOG.md)
python scripts/check_versions_sync.py

# Гигиена текста (mojibake, инородные скрипты, смешанные слова, незакрытые ссылки)
python scripts/check_text_hygiene.py

# Аудит зависимостей (изолированное окружение, блокирующий)
scripts/audit_dependencies.sh

# Тесты
pytest -q

# Проверка CLI
kb-agent --help
kb-agent sources list
```

> **Baseline mypy.** Число ошибок типов зафиксировано в `ci/mypy-baseline.txt`.
> Проверка в CI блокирующая: она падает, если ошибок стало **больше**.
> Если вы осознанно снизили долг — обновите baseline:
> `python scripts/check_mypy_baseline.py --update`.

### 5. Коммит и пуш

Используем [Conventional Commits](https://www.conventionalcommits.org/ru/v1.0.0/):

```bash
git add .
git commit -m "feat: описание вашей фичи"
# или
git commit -m "fix: описание исправления"
git push origin feature/ваша-фича
```

### 6. Pull Request

Откройте PR с описанием:
- Что изменено и почему
- Скриншоты или вывод CLI (если применимо)
- Связанные Issue (если есть)

---

## 📁 Структура проекта

```
personal-kb-agent/
├── README.md              # Документация проекта (RU)
├── README.en.md           # Документация проекта (EN)
├── LICENSE                # MIT лицензия
├── pyproject.toml         # Метаданные, зависимости, скрипты
├── .env.example           # Шаблон переменных окружения
├── .gitignore             # Исключения из git
├── SECURITY.md            # Политика безопасности
├── CHANGELOG.md           # История изменений
├── AGENTS.md              # Инструкция для ИИ-агентов разработки (инварианты)
├── kb_agent/              # Основной пакет
│   ├── __init__.py
│   ├── config.py          # Конфигурация приложения (AppConfig, load_config)
│   ├── cli/               # CLI команды (Typer): kb-agent ...
│   │   ├── main.py        # Точка входа CLI
│   │   ├── output.py      # Общий JSON output helper
│   │   └── commands/
│   │       ├── process.py   # process run/digest/status/doctor/reconcile/backup/retry/skipped
│   │       ├── capture.py   # kb-agent capture <url|file|text>
│   │       ├── confirm.py   # kb-agent confirm <change_id>
│   │       ├── graph_dedup.py # kb-agent graph deduplicate
│   │       └── sources.py   # sources add/remove/enable/disable/list
│   ├── core/              # Ядро логики
│   │   ├── embeddings.py      # Эмбеддинги E5, note_chunks, semantic_search_chunks
│   │   ├── memory.py          # MemoryEngine (долгосрочная память, namespace)
│   │   ├── search.py          # FTS5 + гибридный поиск
│   │   ├── graph.py           # Граф знаний, сущности
│   │   ├── digest.py          # Дайджесты, MOC, проактивные инсайты в дайджесте
│   │   ├── insights.py        # InsightsEngine
│   │   ├── proactive_insights.py # ProactiveInsightEngine
│   │   ├── relevance.py       # Relevance Gate
│   │   ├── contradictions.py  # Детекция противоречий
│   │   ├── update.py          # KnowledgeUpdater
│   │   ├── self_improvement.py# SelfImprovementEngine (промпты)
│   │   ├── metrics.py         # Метрики
│   │   └── import_core.py     # Импорт из Pocket/Obsidian/Notion
│   ├── processing/          # Конвейер обработки
│   │   ├── pipeline.py      # Pipeline (сбор → relevance → LLM → vault)
│   │   ├── llm_client.py    # LLMClient (OpenAI-API, circuit breaker, stream)
│   │   └── privacy.py       # Политика приватности, redaction, is_local_provider
│   ├── sources/           # Источники данных (7 типов)
│   │   ├── registry.py    # SourceRegistry (sources, normalize_source)
│   │   ├── manager.py     # SourceManager (сбор всех/одного источника)
│   │   ├── base.py        # BaseSource
│   │   ├── url_fetch.py   # Общая helpers-функция извлечения URL (SSRF-безопасная)
│   │   ├── telegram.py    # Telegram коллектор
│   │   ├── youtube.py     # YouTube коллектор (yt-dlp субтитры)
│   │   ├── rss.py         # RSS коллектор
│   │   ├── web.py         # Web-страниц коллектор (extract_web_page)
│   │   ├── x.py           # X (Twitter) коллектор
│   │   ├── gmail.py       # Gmail коллектор
│   │   └── local_files.py # Локальные файлы
│   ├── storage/           # Слой хранения (SQLite WAL + FTS5)
│   │   ├── state.py       # StateManager (точка входа в БД)
│   │   ├── db.py          # Database (соединение, транзакции, бэкап)
│   │   ├── migrations.py  # Схема миграций (scheme v39), SCHEMA_VERSION
│   │   ├── vault.py       # VaultManager (.md + YAML frontmatter, атомарная запись)
│   │   ├── repos/         # Репозитории таблиц
│   │   │   ├── notes.py     # NotesRepository (notes, notes_fts)
│   │   │   ├── memory.py    # MemoryRepository (agent_memories)
│   │   │   └── proactive.py # ProactiveRepository (проекты, инсайты)
│   │   ├── catalog.py     # CatalogGenerator (Каталог.md)
│   │   └── pending.py     # PendingManager (подтверждения write-операций)
│   ├── agents/            # Интеграция с внешними агентами
│   │   └── mcp/           # MCP пакет (ресурсы + инструменты)
│   │       ├── server.py    # Точка входа MCP-сервера (stdio/HTTP)
│   │       ├── registry.py  # Реестр инструментов (3 уровня прав)
│   │       ├── runtime.py   # _Runtime кэш, RateLimiter, run_in_executor
│   │       ├── resources.py # Ресурсы kb://*
│   │       ├── tools_memory.py  # kb_remember, kb_recall, kb_forget
│   │       ├── tools_context_pack.py # kb_context_pack
│   │       ├── tools_agent_write.py # kb_draft_note, kb_ingest_url, ...
│   │       ├── tools_proactive.py   # kb_upsert_project_context, kb_ack_insight, ...
│   │       └── tools_search.py  # kb_search, kb_semantic_search, ...
│   │       └── helpers.py   # _error_result, _ok_text, _wrap_untrusted_note
│   ├── utils/             # Утилиты
│   │   ├── net_security.py  # SSRF-защита (safe_fetch_bytes / validate_public_url)
│   │   ├── prompt_security.py # PromptScanner
│   │   ├── logger.py        # Логирование (SecretFilter)
│   │   ├── language.py      # Определение языка
│   │   ├── frontmatter.py   # Парсинг YAML frontmatter
│   │   └── stemmer.py       # Стеммер для FTS5
│   └── resources/         # Ресурсы, упакованные в wheel
│       └── prompts/       # Дефолтные системные промпты (единый источник)
├── config/                # Пользовательские оверрайды конфигурации
│   ├── sources.example.yaml
│   ├── user_profile.example.yaml
│   └── prompts/           # Пользовательские оверрайды промптов
├── scripts/               # Утилиты проверки
│   ├── check_mypy_baseline.py   # Блокирующая проверка типов (baseline)
│   ├── check_prompts_sync.py    # Синхронность промптов
│   ├── check_versions_sync.py   # Синхронность версий
│   ├── check_text_hygiene.py    # Гигиена текста (mojibake, скрипты, ссылки)
│   └── audit_dependencies.sh    # Аудит зависимостей
├── ci/                    # Конфигурация CI
│   └── mypy-baseline.txt  # Допустимое число ошибок mypy (0)
├── tests/                 # Тесты (pytest, incl. tests/test_v071_*.py)
├── docs/                  # Документация
│   ├── architecture.md
│   ├── workflow.md
│   ├── catalog.md
│   ├── youtube-transcripts.md
│   ├── audits/            # Отчёты аудитов и планы исправлений
│   └── history/           # Исторические документы проекта
├── .github/workflows/     # GitHub Actions (ci.yml, collect.yml, publish.yml)
├── .pre-commit-config.yaml
└── SKILL.md               # MCP skill для ИИ-агентов
```

---

## 🎯 Где нужна помощь

- **Новые источники**: Реализуйте `BaseSource` для веб-сайтов, RSS, arXiv, личных файлов
- **Тесты**: Добавьте pytest покрытие для pipeline, relevance gate, storage
- **Документация**: Добавьте больше примеров, переведите на английский
- **CI/CD**: Улучшите GitHub Actions (уже настроен базовый)
- **Публикация**: Помогите с публикацией в PyPI (trusted publishing)
- **Локализация**: Переведите README и docs на английский

---

## 📝 Конвенции коммитов

Используйте Conventional Commits:

- `feat:` — новая фича
- `fix:` — багфикс
- `docs:` — документация
- `refactor:` — рефакторинг
- `test:` — тесты
- `chore:` — обслуживание
- `security:` — безопасность
- `perf:` — производительность

Пример: `feat: add RSS source with article extraction`

---

## 🧪 Написание тестов

- Тесты кладутся в `tests/` с префиксом `test_`
- Используйте `pytest` и фикстуры из `conftest.py`
- Для изоляции используйте временные директории (`tmp_path`)
- Мокайте внешние вызовы (LLM, HTTP, yt-dlp)

Пример:
```python
def test_relevance_gate_filters_spam():
    gate = RelevanceGate({"topics": ["AI"], "relevance_threshold": 0.3})
    result = gate.check("Розыгрыш iPhone 15!", "Спам")
    assert result.relevant is False
    assert "спам" in result.reason.lower()
```

---

## 📄 Лицензия

Участвуя, вы соглашаетесь, что ваши вклады будут лицензированы под MIT License.

---

## ❓ Вопросы?

Откройте [Issue](https://github.com/DenisZakharov2/personal-kb-agent/issues) или начните [Discussion](https://github.com/DenisZakharov2/personal-kb-agent/discussions).