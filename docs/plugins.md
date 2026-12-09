# Плагины источников (P3)

Сторонний сборщик регистрируется через entry point группы `kb_agent.sources`
в своём пакете:

```toml
[project.entry-points."kb_agent.sources"]
my_source = "my_package.sources:collect_my_source"
```

Функция сбора получает только параметры своей сигнатуры из набора
`state`, `state_`, `db`, `source_id`, `url`, `channel`, `feed_url`, `watch_dir`,
`limit` и возвращает dict как у встроенных сборщиков:
`{"source": "my_source", "new": N, "skipped": M}`.

```python
def collect_my_source(state, source_id, url, limit):
    state.enqueue(
        source_id=source_id,
        external_id=f"{url}/1",
        canonical_url=url,
        title="Заголовок",
        raw_text="текст",
        raw_hash="уникальный-хеш",
        published_at=None,
    )
    return {"source": "my_source", "new": 1, "skipped": 0}
```

После установки пакета тип источника доступен в CLI и реестре:

```bash
kb-agent sources add my_source myplugin://feed
kb-agent process run
```

Плагины не появляются в MCP-enum `kb_add_source` (агент не должен добавлять
произвольные типы/URL без участия человека) — добавление выполняется через CLI.
Валидация URL плагина — ответственность самого плагина при сборе; здесь
требуется только непустая строка.

Программная регистрация без установки пакета (для тестов):

```python
from kb_agent.sources.registry import register_source_plugin
register_source_plugin("my_source", collect_my_source)
```
