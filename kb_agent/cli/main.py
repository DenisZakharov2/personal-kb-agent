"""Точка входа CLI для kb-agent (Этапы 1-5).

Команды:
  kb-agent --version               — версия
  kb-agent interview init|status|import-core|periodic — профиль и импорт ядра
  kb-agent process run|digest|status                 — конвейер наполнения
  kb-agent digest --period daily|weekly|all          — дайджест заметок за период (P1-A)
  kb-agent moc                                       — карта контента всех заметок (P1-A)
  kb-agent reindex-embeddings                        — переиндексация эмбеддингов (P2-C)
  kb-agent ask "<вопрос>"          — ответ со ссылками на заметки
  kb-agent search "<запрос>"       — поиск заметок (список)
  kb-agent insights                — инсайты и связи между заметками
  kb-agent update check            — поиск дублей
  kb-agent sources list|add|remove|enable|disable     — управление источниками
  kb-agent pending                 — список pending-запросов write-операций
  kb-agent confirm <change_id>     — подтвердить и применить pending-запрос
  kb-agent sync [--watch --interval 5] — синхронизация с Obsidian Vault (Трек D1)
  kb-agent graph deduplicate — нормализация сущностей графа (Трек D3)
  kb-agent capture <цель> [--now] — быстрый захват контента (Трек D4)
  kb-agent flashcards export — карточки повторения (Трек D5)
  kb-agent feedback rate|tell|metrics|list           — обратная связь
  kb-agent self-improve [rollback] — метрики и откат промптов
  kb-agent mcp-serve               — MCP-сервер для внешних агентов
"""

from __future__ import annotations

import typer

from kb_agent import __version__
from kb_agent.cli.commands.ask import (
    ask_command,
    search_command,
    update_app,
)
from kb_agent.cli.commands.capture import capture_command
from kb_agent.cli.commands.confirm import confirm_command
from kb_agent.cli.commands.feedback import app as feedback_app
from kb_agent.cli.commands.flashcards import flashcards_app
from kb_agent.cli.commands.graph_dedup import graph_deduplicate_command
from kb_agent.cli.commands.insights import insights_app, projects_app
from kb_agent.cli.commands.interview import app as interview_app
from kb_agent.cli.commands.merge import merge_command
from kb_agent.cli.commands.pending import pending_command
from kb_agent.cli.commands.process import (
    app as process_app,
)
from kb_agent.cli.commands.process import (
    process_backup,
    process_doctor,
    process_reindex,
    process_retry,
    process_skipped,
)
from kb_agent.cli.commands.self_improve import app as self_improve_app
from kb_agent.cli.commands.sources import app as sources_app
from kb_agent.cli.commands.sync import sync_command
from kb_agent.config import load_config

app = typer.Typer(
    help="AI-агент для персональной базы знаний",
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"kb-agent {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-v",
        callback=_version_callback,
        is_eager=True,
        help="Вывести версию пакета и выйти",
    ),
) -> None:
    """Корневая команда CLI."""


# Подключаем группы команд
app.add_typer(interview_app, name="interview", help="Вводное интервью и профиль пользователя")
app.add_typer(process_app, name="process", help="Конвейер наполнения базы знаний")
app.add_typer(feedback_app, name="feedback", help="Обратная связь по заметкам и ответам")
app.add_typer(self_improve_app, name="self-improve", help="Самоулучшение под наблюдением человека")
app.add_typer(sources_app, name="sources", help="Управление источниками данных")

# Подключаем отдельные команды Этапа 4
app.command(name="confirm", help="Подтвердить и применить pending-запрос write-операции")(
    confirm_command
)
app.command(name="pending", help="Показать список pending-запросов write-операций")(pending_command)
app.command(
    name="sync",
    help="Двусторонняя синхронизация с Obsidian Vault",
)(sync_command)

# Группа graph (Трек D3).
graph_app = typer.Typer(help="Работа с графом знаний")
graph_app.command(name="deduplicate", help="Нормализация и слияние дублей сущностей")(
    graph_deduplicate_command
)
app.add_typer(graph_app, name="graph", help="Работа с графом знаний")

# Подключаем отдельные команды Этапа 3
app.command(name="ask", help="Задать вопрос базе знаний и получить ответ со ссылками на заметки")(
    ask_command
)
app.command(name="search", help="Поиск заметок по запросу (список результатов)")(search_command)
app.add_typer(
    insights_app,
    name="insights",
    help="Инсайты: пассивный отчёт и проактивные авто-инсайты (config/scan/list/ack)",
)
app.add_typer(
    projects_app,
    name="projects",
    help="Управление активными проектами для проактивных авто-инсайтов",
)

# Подключаем группу update с подкомандой check (Этап 3)
app.add_typer(update_app, name="update", help="Проверка актуализации базы знаний")

# Слияние дублей (раздел 9 аудита)
app.command(
    name="merge",
    help="Объединить две заметки: дубль архивируется, ссылки переносятся на основную",
)(merge_command)


# Быстрый захват контента (Трек D4).
app.command(
    name="capture",
    help="Быстрый захват URL, файла или текста в raw_queue",
)(capture_command)

# Карточки повторения / Active Recall (Трек D5).
app.add_typer(flashcards_app, name="flashcards", help="Экспорт карточек повторения")


# Команда MCP-сервера (Этап 4 + Трек C5: Streamable HTTP).
@app.command(
    name="mcp-serve",
    help="Запустить MCP-сервер для внешних агентов (stdio или Streamable HTTP)",
)
def mcp_serve(
    transport: str = typer.Option(
        "stdio",
        "--transport",
        "-t",
        help="Транспорт: stdio или http",
    ),
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        help="Хост для HTTP-транспорта (по умолчанию только localhost)",
    ),
    port: int = typer.Option(
        8765,
        "--port",
        "-p",
        help="Порт для HTTP-транспорта",
    ),
) -> None:
    """Запускает MCP-сервер через stdio или Streamable HTTP для доступа внешних агентов."""
    import asyncio

    from kb_agent.agents.mcp.server import main as mcp_main

    asyncio.run(mcp_main(transport=transport, host=host, port=port))


# Команды аудита/восстановления (Волна 1) — доступны как kb-agent <команда>
app.command(name="reindex", help="Перестроить notes_fts из файлов vault (frontmatter)")(
    process_reindex
)
app.command(name="doctor", help="Проверка целостности базы знаний (раздел 9 аудита)")(
    process_doctor
)
app.command(name="retry", help="Повторная обработка элемента очереди")(process_retry)
app.command(
    name="skipped",
    help="Просмотр пропущенных/ошибочных элементов очереди (kb-agent retry <id> вернёт в new)",
)(process_skipped)
app.command(name="backup", help="Экспорт SQLite + vault в zip-архив")(process_backup)


# Импорт существующих Markdown/TXT файлов (раздел 9 аудита).
# Регистрируется отдельно: «import» — зарезервированное слово Python, поэтому
# команда выносится на корень как `kb-agent import <путь>`.
from kb_agent.cli.commands.import_cmd import import_command

app.command(
    name="import",
    help="Импортировать заметки из локальных Markdown/TXT, Obsidian, Notion или Pocket",
)(import_command)

# Качество знаний и граф (P3, перенесены в тематические модули при Трек B4).
from kb_agent.cli.commands.digest import digest_command, moc_command
from kb_agent.cli.commands.graph import detect_contradictions_command, export_graph_command
from kb_agent.cli.commands.metrics import (
    cleanup_memories_command,
    metrics_command,
    summarize_sessions_command,
    watch_local_command,
    webui_command,
)

app.command(
    name="detect-contradictions",
    help="Найти противоречия между заметками темы (LLM) и сохранить связи contradicts",
)(detect_contradictions_command)
app.command(
    name="cleanup-memories",
    help="Удалить истёкшие факты долговременной памяти агента",
)(cleanup_memories_command)
app.command(
    name="summarize-sessions",
    help="Суммаризировать сессии агента с накопившимися фактами",
)(summarize_sessions_command)
app.command(
    name="metrics",
    help="Показать метрики состояния базы (очередь, embeddings, память, LLM)",
)(metrics_command)
app.command(
    name="watch-local",
    help="Наблюдать за папкой локальных файлов и импортировать изменения",
)(watch_local_command)
app.command(
    name="webui",
    help="Запустить локальный Web UI базы знаний (extra webui)",
)(webui_command)
app.command(
    name="export-graph",
    help="Экспортировать граф знаний (заметки, связи, сущности) в json или obsidian",
)(export_graph_command)


# Команды digest и MOC (P1-A, перенесены в kb_agent/cli/commands/digest.py при Трек B4).
app.command(
    name="digest",
    help="Сформировать дайджест заметок за период и сохранить в vault/Digests/",
)(digest_command)
app.command(
    name="moc",
    help="Сформировать карту контента (MOC) всех заметок и сохранить в vault/MOC.md",
)(moc_command)


# Семантический поиск (P2-C).
@app.command(
    name="reindex-embeddings",
    help="Переиндексировать эмбеддинги всех заметок для семантического поиска",
)
def reindex_embeddings_command() -> None:
    """Пересчитывает эмбеддинги всех заметок и сохраняет в note_embeddings."""
    from kb_agent.core.runtime_services import runtime_services
    from kb_agent.storage.state import StateManager

    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    engine = runtime_services.get_embedding_engine(config)
    try:
        if not engine.is_available():
            typer.echo(
                "semantic search недоступен: установите sentence-transformers "
                "(pip install '.[semantic]') или задайте KB_EMBEDDING_PROVIDER=ollama/openai",
                err=True,
            )
            raise typer.Exit(code=1)
        stats = engine.embed_notes(state)
        typer.echo(
            f"Эмбеддинги: индексировано={stats['indexed']}, "
            f"пропущено={stats['skipped']}, ошибок={stats['errors']}"
        )
    finally:
        state.close()
        runtime_services.close()


if __name__ == "__main__":
    app()
