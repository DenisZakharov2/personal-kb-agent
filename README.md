# Второй мозг (personal-kb-agent)

> Собирайте, структурируйте и используйте знания из Telegram, YouTube, RSS, веб-страниц, email, X и локальных файлов — вместе со своим ИИ-агентом.

[![PyPI version](https://img.shields.io/pypi/v/personal-kb-agent.svg)](https://pypi.org/project/personal-kb-agent/)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20|%203.11%20|%203.12-green.svg)](https://python.org)
[![Obsidian](https://img.shields.io/badge/Obsidian-compatible-blueviolet)](https://obsidian.md)
[![MCP Ready](https://img.shields.io/badge/MCP-ready-orange)](https://modelcontextprotocol.io)

---

## 🎯 Что это и зачем нужно

### Проблема, которую решает kb-agent

Ежедневно получаете поток полезной информации из Telegram-каналов, YouTube и своих файлов. Часть материалов теряется, часть забывается, а связей между разными источниками почти не остаётся. Чтобы найти нужную мысль, приходится перечитывать десятки постов вручную.

**kb-agent** решает эту проблему: он автоматически собирает материалы из выбранных вами источников, суммаризирует их через LLM и сохраняет структурированные заметки в ваш Obsidian vault. Заметки получают теги, темы и ссылку на источник; связи между заметками хранятся в таблице `note_links`. Все заметки проиндексированы и доступны для поиска — как вам, так и любому ИИ-агенту (Cursor, Claude Code, Hermes, OpenCode и др.).

### JTBD (Задачи, которые решает пользователь)

| Как раньше | С kb-agent |
|------------|------------|
| Вручную перечитывать каналы и видео, чтобы не упустить полезное | Автоматический сбор новых постов и видео (по cron или вручную) |
| Записывать важные мысли в разные файлы, теряя связь между ними | Структурированные заметки с тегами, темами и ссылкой на источник |
| Долго искать, где именно вы читали про какую-то тему | Поиск по всей базе знаний за секунды (FTS5) |
| Забывать, какие инсайты вы уже открывали | Автоматические инсайты — повторяющиеся темы, противоречия, скрытые зависимости |
| Не знать, с чего начать формирование базы знаний | Вводное интервью — агент помогает определить цели, темы и источники |

---

## 💡 Что вы получаете

### Для человека (пользователя Obsidian / KB)

| Выгода | Как это работает |
|--------|------------------|
| **Ничего не теряется** | Пост или видео попадает в очередь → relevance-фильтрация → суммаризация → заметка в vault (неподходящие или необработанные материалы пропускаются) |
| **Видеть связи между источниками** | Заметки получают теги, темы и ссылку на исходный материал; связи между заметками хранятся в таблице `note_links` |
| **Быстро находить нужное** | Полнотекстовый поиск (FTS5) по всем заметкам + команда `kb-agent ask` |
| **Получать инсайты без усилий** | Агент находит повторяющиеся темы и связи между заметками (по общим тегам, топ-3) |
| **Управлять потоком информации** | Добавляйте/удаляйте источники одной командой, без правки кода |
| **Контроль качества** | Оцените каждую заметку (1–5), агент подстроится под ваши предпочтения |

### Для ИИ-агентов (Cursor, Claude Code, Hermes, OpenCode, Kimi Claw и др.)

| Выгода | Как это работает |
|--------|------------------|
| **Поиск и ответы с цитатами (Read-only)** | 13 инструментов: FTS5/семантический/гибридный поиск (`kb_search`, `kb_semantic_search`, `kb_hybrid_search`), `kb_get_note`, `kb_ask_with_sources`, граф (`kb_get_entity`, `kb_graph_neighbors`), `kb_get_insights`, `kb_recall`, `kb_metrics`, статус источников и предложений |
| **Память, граф и генерация (Direct Write)** | 7 инструментов с rate limit: долговременная память (`kb_remember`, `kb_forget`, `kb_summarize_session`), поиск противоречий (`kb_detect_contradictions`), генерация дайджестов/MOC/графа (`kb_digest`, `kb_moc`, `kb_export_graph`) |
| **Безопасное управление (Pending Write)** | 7 инструментов (`kb_add_source`, `kb_remove_source`, `kb_enable_source`, `kb_update_profile`, `kb_revert_prompt`, `kb_reject_proposal`, `kb_propose_merge`) создают pending-запрос и применяются только после подтверждения человеком через `kb-agent confirm <id>` |

---

## 🚀 Быстрый старт

### 1. Установка

```bash
# Клонируйте репозиторий
git clone https://github.com/DenisZakharov2/personal-kb-agent.git
cd personal-kb-agent

# Установите зависимости (включая yt-dlp для YouTube)
pip install -e .

# Проверьте установку
kb-agent --version
```

### 2. Настройка (.env)

```bash
cp .env.example .env
# Отредактируйте .env — укажите путь к vault, каналы, ключ LLM
```

| Переменная | Что указать | Пример |
|------------|-------------|--------|
| `KB_VAULT_PATH` | Путь к вашему Obsidian vault | `/home/user/Documents/KB` |
| `KB_TELEGRAM_CHANNELS` | Каналы Telegram через запятую | `ragnarokzone,paragonzone,rubiconzone` |
| `KB_YOUTUBE_CHANNELS` | YouTube каналы (полные URL) | `https://youtube.com/@amorev,https://youtube.com/@rubiconzone` |
| `KB_LLM_PROVIDER` | Провайдер LLM | `openai`, `kimi`, `ollama`, `openrouter` |
| `KB_OPENAI_API_KEY` | Ваш API-ключ | `sk-...` |
| `KB_OPENAI_BASE_URL` | URL API провайдера | `https://api.openai.com/v1` |

### 3. Первое интервью (обязательно перед стартом)

```bash
kb-agent interview init
```

Агент задаст несколько вопросов о целях, темах, источниках и частоте сбора — и создаст ваш `user_profile.yaml`.

### 4. Запуск конвейера

```bash
# Собрать материалы из всех источников и суммаризировать в vault
kb-agent process run

# Или получить дайджест запуска
kb-agent process digest
```

#### Коды выхода `kb-agent process run` (P2-14)

| Код | Значение | Когда возвращается |
|-----|----------|--------------------|
| `0` | Успех | Все источники собраны без ошибок, обработка очереди прошла без сбоев |
| `1` | Ошибка сбора/обработки | Есть хоть одна ошибка сбора источника или обработки очереди (partial success считается ошибкой) |
| `2` | Критическая ошибка конфигурации | Не удалось загрузить конфигурацию (нет профиля, некорректные пути и т.д.) |

При любом сбое CLI печатает блок **Ошибки сбора источников:** с `source_id` и текстом ошибки для каждого упавшего источника, а при `processing_failed > 0` — отдельный блок **Ошибок обработки очереди**. JSON-вывод (`--json`) содержит секции `health` (статус каждого источника) и `summary` (итоги).

### 5. Работа с базой знаний

```bash
# Задать вопрос и получить ответ со ссылками на заметки
kb-agent ask "Что я накопил по теме ИИ-агентов?"

# Поиск заметок (список)
kb-agent search "автоматизация n8n"

# Инсайты — связи между заметками (таблица note_links)
kb-agent insights

# Проверка на дубликаты
kb-agent update check

# Дайджест новых заметок за период (daily/weekly/all) -> vault/Digests/
kb-agent digest --period daily
kb-agent digest --period weekly --output stdout    # или telegram (нужны KB_TELEGRAM_BOT_TOKEN/CHAT_ID)
# Scheduled-дайджест: KB_DIGEST_ENABLED=true + KB_DIGEST_SCHEDULE=daily|weekly|all — в конце `process run`, если за сегодня ещё нет

# Карта контента: общий MOC.md, одной темы или по всем темам -> vault/MOC/
kb-agent moc
kb-agent moc --topic "ИИ-агенты"
kb-agent moc --all

# Optional: метрики базы, наблюдение за папкой, локальный Web UI (extra webui)
kb-agent metrics
kb-agent summarize-sessions   # авто-суммаризация сессий агента с накопившимися фактами
kb-agent watch-local /home/user/Documents/notes --interval 300
kb-agent webui --port 8000

# Переиндексация эмбеддингов для семантического/гибридного поиска
# (нужен extra: pip install -e ".[semantic]")
kb-agent reindex-embeddings

# P3: противоречия между заметками (LLM) -> связи contradicts в note_links
kb-agent detect-contradictions --topic "ИИ-агенты"

# P3: экспорт графа знаний (json или obsidian Markdown с wikilinks)
kb-agent export-graph --format obsidian

# P3: предложения по слиянию похожих заметок
kb-agent update suggest-merges   # pipeline также сам создаёт pending-подсказки слияний для новых заметок (применение — kb-agent confirm)

# P3: ask с потоковым выводом и без списка источников
kb-agent ask "Что накопилось по ИИ?" --stream --no-with-sources
```

### 6. Управление источниками

```bash
# Список всех источников
kb-agent sources list

# Добавить канал Telegram
kb-agent sources add telegram https://t.me/s/novyikanal

# Добавить YouTube канал
kb-agent sources add youtube https://youtube.com/@novyykanal

# Добавить RSS-фид
kb-agent sources add rss https://example.com/feed.xml

# Добавить папку с локальными файлами (.md, .markdown, .txt, .pdf, .docx)
kb-agent sources add local_files /home/user/Documents/notes

# Добавить web-страницу (основной текст статьи извлекается автоматически)
kb-agent sources add web https://example.com/article

# Email: папка IMAP (подключение — KB_EMAIL_IMAP_HOST/USER/PASSWORD в .env)
kb-agent sources add email INBOX

# X/Twitter: один твит по URL (syndication API); несколько твитов — несколько источников
kb-agent sources add x https://x.com/user/status/1234567890

# Включить/выключить источник
kb-agent sources enable tg_ragnarokzone
kb-agent sources disable yt_staryykanal

# Удалить источник
kb-agent sources remove tg_staryykanal
```

> ⚠️ Команды `kb-agent sources ...` пишут в каноническое хранилище источников (SQLite). Изменения, пришедшие из MCP-инструментов (агент), создают pending-запрос — его нужно подтвердить командой `kb-agent confirm <id>`.

### 7. MCP-сервер для AI-агентов

```bash
# Запустить сервер (один раз, в терминале или как сервис)
kb-agent mcp-serve
```

Подключите в вашем AI-агенте (например, в `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "kb-agent": {
      "command": "kb-agent",
      "args": ["mcp-serve"]
    }
  }
}
```

Теперь ваш агент может:
- Искать по вашим заметкам: `kb_search("ИИ-агенты")`
- Читать содержимое заметки: `kb_get_note("note_id")`
- Получать инсайты: `kb_get_insights()`
- Смотреть метрики базы: `kb_metrics()` — снимок в `structuredContent` (read-only)
- Предлагать изменения источников и профиля: `kb_add_source(...)` → подтверждение через `kb-agent confirm <change_id>`
- Работать с долговременной памятью:
  - `kb_remember(content, tags, importance, session_id, ttl_days)` — сохранить факт
  - `kb_recall(query, limit, session_id, min_importance, include_kb)` — вспомнить факты (гибридный поиск: память + база знаний; ответ включает структурированный JSON-блок)
- Семантический и гибридный поиск (нужен индекс `kb-agent reindex-embeddings`):
  - `kb_semantic_search(query, limit, min_similarity)` — поиск по embeddings, структурированный ответ с `relevance_reason`
  - `kb_hybrid_search(query, limit, min_similarity, fts_limit, alpha)` — FTS5 + семантика, `score = alpha·fts + (1−alpha)·cosine`
  - `kb_ask_with_sources(query, limit, alpha)` — гибридный поиск + LLM-ответ с цитатами и источниками одним вызовом
  - Приватные заметки внешнему агенту через эти инструменты не выдаются
  - `kb_forget(memory_id)` — удалить факт из памяти
  - `kb_summarize_session(session_id)` — суммаризация фактов сессии агента (сохраняется в сессию)
- Граф знаний и качество (P3):
  - `kb_get_entity(name)` — заметки по сущности из структурированных фактов
  - `kb_graph_neighbors(note_id, depth)` — соседи по связям и общим сущностям
  - `kb_detect_contradictions(topic)` — найти противоречия и записать связи `contradicts`
  - `kb_export_graph(format)` — экспорт графа в `vault/Graph/`

---

## 🏗️ Архитектура

```
┌─────────────────────────────────────────────────────────┐
│                       ЧЕЛОВЕК                            │
│  Цели • Вопросы • Обратная связь • Управление источниками │
└──────────────────────┬───────────────────────────────────┘
                       │ CLI / MCP
┌──────────────────────▼───────────────────────────────────┐
│                    kb-agent CLI / MCP                     │
│  ask • search • insights • sources • process • feedback   │
│  self-improve • interview • mcp-serve                     │
└──────────────────────┬───────────────────────────────────┘
                       │
┌──────────────────────▼───────────────────────────────────┐
│              Конвейер (Pipeline)                          │
│  Сбор → Relevance Gate → LLM суммаризация → Vault        │
└──────────────────────┬───────────────────────────────────┘
                       │
    ┌──────────────────┼──────────────────┐
    ▼                  ▼                  ▼
 raw_queue        notes_fts (FTS5)   note_links
 (SQLite)         (полнотекстовый     (связи между
                  поиск)              заметками)
```

**Стек:** Python 3.10+, SQLite + FTS5, Pydantic v2, Typer, Rich, httpx, MCP, PyYAML.

---

## 📋 Возможности по этапам

| Этап | Что сделано | Статус |
|------|-------------|--------|
| **Этап 1** | Основа, интервью, импорт ядра, SQLite схема | ✅ |
| **Этап 2** | Надёжный конвейер наполнения (сбор + суммаризация + vault) | ✅ |
| **Этап 3** | Поиск (FTS5), LLM-ответы, поиск дублей, инсайты (темы, пробелы, связи) | ✅ |
| **Этап 4** | MCP-сервер (read + write через pending), `--json` для CLI, управление источниками | ✅ |
| **Этап 5** | Обратная связь, версии промптов и откат, ежемесячное интервью, самоулучшение | ✅ |

---

## 🔄 Как конвейер работает под капотом

1. **Сбор** — новые посты из Telegram и видео из YouTube попадают в `raw_queue`
2. **Relevance Gate** — материал проверяется на соответствие вашим целям и темам из профиля
3. **Суммаризация** — LLM перестраивает сырой текст в структурированную заметку (суть, идеи, инструменты, выводы, теги)
4. **Запись** — заметка сохраняется в тематическую папку vault с YAML frontmatter
5. **Индексация** — заметка добавляется в FTS5-индекс для поиска
   После индексации pipeline ищет похожие существующие заметки и создаёт pending-подсказки слияний (`merge_notes`, без дублей) — применяются только через `kb-agent confirm`
6. **Каталог** — `Каталог.md` пересобирается автоматически
7. **Дайджест** — `Дайджест.md` в vault со статистикой запуска

---

## 🔐 Безопасность и приватность

### Модель передачи данных внешнему LLM (6.2)

Заметки, база состояния и профиль хранятся локально на вашем компьютере.
Однако **сырые тексты, найденные заметки и метаданные отправляются настроенному
внешнему OpenAI-совместимому endpoint** (OpenAI, Kimi, OpenRouter, Ollama и др.)
для суммаризации и поисковых ответов:

| Что отправляется | Кому | Когда |
|------------------|------|-------|
| Сырой текст поста/видео (`raw_text`) | Настроенный LLM-провайдер (`KB_OPENAI_BASE_URL`) | При суммаризации в конвейере (`kb-agent process run`) |
| Фрагменты заметок (snippets) + метаданные (ID, title, теги, URL источника) | Настроенный LLM-провайдер | При поисковых ответах (`kb-agent ask`, `kb_search` через MCP) |
| Метаданные источников (source_id, channel, canonical_url) | Настроенный LLM-провайдер | При суммаризации и поиске |
| API-ключ (`KB_OPENAI_API_KEY`) | Внешний провайдер (только если не Ollama/локальный) | Каждый запрос к LLM |

Если важна полная локальность, используйте локального провайдера (Ollama) без
API-ключа и включите режим локальной обработки (см. ниже).

### Режим локальной обработки (6.2)

Переменная `KB_LOCAL_PROCESSING_MODE=true` включает режим, при котором данные
не отправляются внешнему LLM-провайдеру. Работает **только** с локальным
провайдером: `ollama`, `local` либо `custom` с loopback-адресом
(`localhost`/`127.0.0.1`). Если в этом режиме выбран внешний провайдер
(OpenAI, Kimi, OpenRouter), запрос к LLM **не выполняется** — конвейер
завершается с ошибкой, данные наружу не уходят.

```bash
export KB_LOCAL_PROCESSING_MODE=true
export KB_LLM_PROVIDER=ollama
export KB_OPENAI_BASE_URL=http://localhost:11434/v1
kb-agent process run
```

### Redaction — исключение чувствительных данных (6.2)

Переменные `KB_REDACT_FIELDS` и `KB_REDACT_SOURCES` позволяют исключить
чувствительные поля и источники из отправки внешнему LLM:

```bash
# Исключить поля email, phone, URL источников из отправки LLM
export KB_REDACT_FIELDS="email,phone,canonical_url"

# Исключить весь контент отдельных источников
export KB_REDACT_SOURCES="tg_private_chan,yt_internal_channel"
```

Как это работает:

- **Поля** (`KB_REDACT_FIELDS`) — значения вырезаются из текста запроса
  (поддерживаются `email`, `phone`, `url`/`canonical_url`, `username`,
  `secret`, `token`, `password`; для неизвестного имени поля вырезается
  вся строка с упоминанием поля).
- **Источники** (`KB_REDACT_SOURCES`) — элементы очереди из этих источников
  помечаются `skipped` (контент не суммаризируется и наружу не уходит),
  а заметки из этих источников не попадают в контекст LLM-ответа.

Redaction применяется только к внешним провайдерам: локальная модель получает
данные без изменений, потому что они не покидают машину.

### Метки чувствительности в MCP (6.2)

Заметки и источники можно помечать как приватные (`is_private = 1`).
Приватные заметки **не возвращаются** внешнему агенту через `kb_get_note` и
фильтруются из результатов `kb_search` для внешнего MCP-клиента. Чувствительность
отмечается полями `is_private` и `sensitivity` (public/internal/private/secret)
в структурированном ответе MCP.

### Контракт `kb_search` (MCP)

Структурированный ответ `kb_search` содержит:

| Поле | Значение |
|------|----------|
| `items` | Заметки текущей страницы (максимум 20 за вызов) |
| `returned` | Сколько заметок в этой странице |
| `total` | **Общее** число заметок по запросу (точный подсчёт по FTS) |
| `has_more` | Есть ли ещё страницы |
| `next_cursor` | Курсор следующей страницы (`null`, если страниц больше нет) |

Значение `total` — честный подсчёт по всем совпадениям, а не оценка по странице:
по нему можно корректно строить пагинацию.

### Состояние базы в CI (GitHub Actions)

Ежедневный workflow `KB Collect` сохраняет состояние (vault + `state.db`)
между запусками. Открытым текстом эти данные не публикуются: архив шифруется
(`openssl aes-256-cbc -pbkdf2`) ключом из секрета `KB_STATE_ENCRYPTION_KEY`,
в артефакт попадает только зашифрованный файл (срок хранения — 7 дней).
Если секрет не задан, состояние не сохраняется вовсе.

```bash
# Создать ключ для секрета KB_STATE_ENCRYPTION_KEY
openssl rand -base64 32
```

Репозиторий намеренно публичный: код и документация доступны всем, а содержимое
базы знаний — только зашифрованным. Подробности — в
[SECURITY.md](SECURITY.md#публичный-репозиторий).

### Цепочка недоверенного контента и действий агента (6.1)

- **Нет confirm-инструмента в MCP.** Модель не может подтвердить изменение
  самостоятельно. Подтверждение человека — только через отдельный CLI-канал:
  `kb-agent confirm <id>` (или `kb-agent confirm <id> --revision N`).
- **Write-инструменты MCP** (`kb_add_source`, `kb_remove_source`,
  `kb_enable_source`, `kb_update_profile`, `kb_revert_prompt`) создают
  pending-предложение, но не применяют его. Применение требует человеческого
  подтверждения через CLI.
- **Каждое pending-предложение содержит:** diff, payload_hash, base_revision,
  автора (created_by), время истечения (TTL/expires_at), одноразовый
  идентификатор (change_id).
- **При подтверждении атомарно проверяются:** status='pending', payload_hash
  (параметры не подменялись), актуальная ревизия объекта.
- **Мета-данные происхождения** каждого фрагмента (URL, source, note_id,
  метка `untrusted_content`) включаются в MCP-ответы (`kb_search`,
  `kb_get_note`).
- **Allowlist источников и URL:** при добавлении источника через MCP хост
  валидируется против allowlist доверенных доменов (t.me, youtube.com,
  youtu.be и т.д.). yt-dlp ограничен известными YouTube-доменами.
- **Защита от prompt injection:** модель не имеет инструментов прямой записи.
  Вредоносный текст в заметке не может привести к удалению источника или
  изменению профиля — только к созданию pending-предложения, которое требует
  отдельного человеческого подтверждения.

### Опасный latent API записи конфигурации (6.3)

`apply_config_proposal` ограничен строгим allowlist конфигурационных файлов,
выполняет атомарную запись (temp-файл + os.replace) и проверяет diff перед
записью. Попытка записи вне allowlist отклоняется.

---

## 📊 Обратная связь и самоулучшение

```bash
# Оценить заметку (1–5)
kb-agent feedback rate <note_id> 5 --comment "Отличная суммаризация"

# Оставить произвольное сообщение
kb-agent feedback tell "Нужно больше примеров кода"

# Посмотреть метрики качества
kb-agent feedback metrics

# Посмотреть предложения по улучшению промптов
kb-agent self-improve
```

## Самоулучшение (self-improve)

Все подкоманды поддерживают флаг `--json` (`-j`) для машинного вывода.

```bash
# Показать метрики обратной связи и список предложений
kb-agent self-improve

# Список предложений (по умолчанию со статусом proposed)
kb-agent self-improve list
kb-agent self-improve list --status proposed
kb-agent self-improve list --status rejected --json

# Предложить изменение промпта
kb-agent self-improve propose-prompt agent_prompt "нужна ясность суммаризации" "новый текст промпта"
# либо содержимое из файла:
kb-agent self-improve propose-prompt agent_prompt "причина" --content-file prompts/new_agent_prompt.md

# Применить предложение промпта (требует проверки тестовым набором и подтверждения)
kb-agent self-improve apply-prompt <proposal_id> "итоговый текст промпта"
kb-agent self-improve apply-prompt <proposal_id> --content-file prompts/final.md --confirmed-by user

# Отклонить предложение
kb-agent self-improve reject <proposal_id>

# Предложить изменение конфигурации
kb-agent self-improve propose-config data/sources.yaml "старое" "новое" "причина"

# Применить предложение конфига
kb-agent self-improve apply-config <proposal_id> "итоговое значение"

# Откатить промпт к версии
kb-agent self-improve rollback agent_prompt 1
```

Предложения хранятся в SQLite (`prompt_proposals`) и проходят путь:
`proposed → confirmed → applied/rejected/failed`.

Применение промпта и конфига требует проверки изменения на тестовом наборе
(`tests/eval_set.json`) и явного подтверждения пользователя — изменения не
применяются автоматически. Откат промпта (`rollback`) тоже требует
подтверждения.

Агент собирает ваши оценки (`kb-agent feedback rate/tell`) и считает среднюю
оценку. Автоматические предложения по улучшению формируются на основе накопленной
обратной связи.

---

## 🤝 Участие в развитии

Проект развивается открыто. Вы можете:

- Сообщать о багах и предлагать функции через GitHub Issues
- Присылать Pull Requests с улучшениями
- Добавлять новые источники (наследуйте `BaseSource` из `kb_agent/sources/base.py`)

Все изменения в коде — под лицензией MIT.

---

## 📄 Лицензия

MIT — см. [`LICENSE`](LICENSE).

---

## 🔗 Связанные проекты

- [Obsidian](https://obsidian.md) — хранилище заметок (vault)
- [Model Context Protocol (MCP)](https://modelcontextprotocol.io) — стандарт для AI-агентов
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — сбор YouTube метаданных и субтитров

---

*Сделано с ❤️ для осознанного управления знаниями. Если вам помог этот проект — поставьте ⭐️ и поделитесь с коллегами.*
