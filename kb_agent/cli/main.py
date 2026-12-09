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
  kb-agent feedback rate|tell|metrics|list           — обратная связь
  kb-agent self-improve [rollback] — метрики и откат промптов
  kb-agent mcp-serve               — MCP-сервер для внешних агентов
"""

from __future__ import annotations

import typer

from kb_agent import __version__
from kb_agent.agents.mcp_server import main as mcp_main
from kb_agent.cli.commands.ask import (
    ask_command,
    insights_command,
    search_command,
    update_app,
)
from kb_agent.cli.commands.confirm import confirm_command
from kb_agent.cli.commands.feedback import app as feedback_app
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
app.add_typer(feedback_app, name="feedback", help="Обратная связь по заметкам и ответам (Этап 5)")
app.add_typer(
    self_improve_app, name="self-improve", help="Самоулучшение под наблюдением человека (Этап 5)"
)
app.add_typer(sources_app, name="sources", help="Управление источниками данных (Этап 4/5)")

# Подключаем отдельные команды Этапа 4
app.command(name="confirm", help="Подтвердить и применить pending-запрос write-операции")(
    confirm_command
)
app.command(name="pending", help="Показать список pending-запросов write-операций (Этап 4)")(
    pending_command
)

# Подключаем отдельные команды Этапа 3
app.command(name="ask", help="Задать вопрос базе знаний и получить ответ со ссылками на заметки")(
    ask_command
)
app.command(name="search", help="Поиск заметок по запросу (список результатов)")(search_command)
app.command(name="insights", help="Показать инсайты: повторяющиеся темы, связи между заметками")(
    insights_command
)

# Подключаем группу update с подкомандой check (Этап 3)
app.add_typer(update_app, name="update", help="Проверка актуализации базы знаний (Этап 3)")

# Слияние дублей (раздел 9 аудита)
app.command(
    name="merge",
    help="Объединить две заметки: дубль архивируется, ссылки переносятся на основную",
)(merge_command)


# Команда MCP-сервера (Этап 4)
@app.command(
    name="mcp-serve",
    help="Запустить MCP-сервер для внешних агентов (чтение + pending-запись с подтверждением через CLI)",
)
def mcp_serve() -> None:
    """Запускает MCP-сервер через stdio для доступа внешних агентов."""
    import asyncio

    asyncio.run(mcp_main())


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

app.command(name="import", help=import_command.__doc__)(import_command)

# Качество знаний и граф (P3).
from kb_agent.cli.commands.p3 import (
    cleanup_memories_command,
    detect_contradictions_command,
    export_graph_command,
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


# Дата digest и MOC (P1-A).
@app.command(
    name="digest",
    help="Сформировать дайджест заметок за период и сохранить в vault/Digests/",
)
def digest_command(
    period: str = typer.Option(
        "daily",
        "--period",
        "-p",
        help="Период: daily / weekly / all",
    ),
    output: str = typer.Option(
        "vault",
        "--output",
        "-o",
        help="Куда выводить: vault (файл), stdout (в терминал), telegram (бот, нужны KB_TELEGRAM_*)",
    ),
) -> None:
    """Формирует дайджест заметок за период через LLM и сохраняет в vault/Digests/YYYY-MM-DD.md."""
    if output not in ("vault", "stdout", "telegram"):
        typer.echo(f"Ошибка: неизвестный --output {output!r} (vault|stdout|telegram)")
        raise typer.Exit(code=2)
    from kb_agent.core.digest import build_digest
    from kb_agent.processing.llm_client import LLMClient
    from kb_agent.storage.state import StateManager

    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    llm = LLMClient(config)
    try:
        try:
            path = build_digest(state, llm, config, period=period, output=output)
        except Exception as exc:
            typer.echo(f"Ошибка формирования дайджеста: {exc}")
            raise typer.Exit(code=1) from exc
        if path is not None:
            typer.echo(f"Дайджест сохранён: {path}")
        elif output == "telegram":
            typer.echo("Дайджест отправлен в Telegram")
    finally:
        state.close()


@app.command(
    name="moc",
    help="Сформировать карту контента (MOC) всех заметок и сохранить в vault/MOC.md",
)
def moc_command(
    topic: str = typer.Option(
        None, "--topic", help="MOC только для одной темы -> vault/MOC/<тема>.md"
    ),
    all_topics: bool = typer.Option(
        False, "--all", help="MOC по каждой теме -> vault/MOC/<тема>.md"
    ),
) -> None:
    """Формирует карту контента (MOC); без флагов — общий vault/MOC.md."""
    if topic and all_topics:
        typer.echo("Ошибка: --topic и --all взаимоисключающи")
        raise typer.Exit(code=2)
    from kb_agent.core.digest import build_moc
    from kb_agent.processing.llm_client import LLMClient
    from kb_agent.storage.state import StateManager

    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    llm = LLMClient(config)
    try:
        result = build_moc(state, llm, config, topic=topic, all_topics=all_topics)
        if isinstance(result, list):
            for path in result:
                typer.echo(f"MOC сохранён: {path}")
            if not result:
                typer.echo("Заметок пока нет: MOC не создан.")
        else:
            typer.echo(f"MOC сохранён: {result}")
    finally:
        state.close()


# Семантический поиск (P2-C).
@app.command(
    name="reindex-embeddings",
    help="Переиндексировать эмбеддинги всех заметок для семантического поиска",
)
def reindex_embeddings_command() -> None:
    """Пересчитывает эмбеддинги всех заметок и сохраняет в note_embeddings."""
    from kb_agent.config import load_config
    from kb_agent.core.embeddings import EmbeddingEngine
    from kb_agent.storage.state import StateManager

    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    engine = EmbeddingEngine(config=config)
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


if __name__ == "__main__":
    app()
