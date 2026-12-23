# Второй мозг (`personal-kb-agent`)

> Ваш личный ИИ-помощник, который собирает полезное из Telegram, YouTube, статей и документов, раскладывает по полочкам в Obsidian и служит долговременной памятью для ваших ИИ-агентов.

[License: MIT](LICENSE) [Python 3.10+](https://python.org) [Obsidian](https://obsidian.md) [MCP Ready](https://modelcontextprotocol.io)

## Что это делает

`personal-kb-agent` автоматически собирает материалы из ваших источников (Telegram-каналы, YouTube, RSS, веб-страницы, почта, локальные файлы), делает ИИ-конспект и сохраняет структурированные заметки в ваш Obsidian-vault. Заметки связываются между собой, индексируются для поиска и доступны любому ИИ-агенту (Cursor, Claude Code, OpenCode, Hermes) через MCP.

Все данные хранятся **у вас локально** — в обычных Markdown-файлах и SQLite.

## Быстрый старт

```bash
git clone https://github.com/DenisZakharov2/personal-kb-agent.git
cd personal-kb-agent
pip install -e .
cp .env.example .env
# отредактируйте .env: укажите KB_VAULT_PATH и ключ LLM
kb-agent interview init
kb-agent process run
kb-agent ask "Что интересного собралось?"
```

## Основные команды

| Задача | Команда |
|--------|---------|
| Собрать материалы и сделать конспекты | `kb-agent process run` |
| Сохранить статью/видео по ссылке | `kb-agent capture url "https://..."` |
| Задать вопрос по базе | `kb-agent ask "Ваш вопрос"` |
| Дайджест за неделю | `kb-agent digest --period weekly` |
| Карта знаний (MOC) | `kb-agent moc --all` |
| Карточки Anki | `kb-agent flashcards export` |
| Веб-интерфейс | `kb-agent webui` |
| Добавить источник | `kb-agent sources add telegram <канал>` |
| MCP-сервер для ИИ-агентов | `kb-agent mcp-serve` |

## Подключение к ИИ-агенту (MCP)

Добавьте в конфиг вашего агента (например, `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "personal-kb": {
      "command": "kb-agent",
      "args": ["mcp-serve"]
    }
  }
}
```

Чтение и поиск доступны сразу; критичные изменения (источники, профиль) применяются только после вашего подтверждения через `kb-agent confirm <id>`.

## Приватность и контроль

* Ваши данные — у вас на диске (Markdown + SQLite).
* Человек всегда главный: важные изменения применяются только с вашего согласия.
* Локальный режим: можно работать через Ollama без внешних API.
* Приватные заметки исключаются из дайджестов, карт тем и выдачи ИИ-агентам.

## Лицензия

MIT — см. [LICENSE](LICENSE).
