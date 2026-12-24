"""Команды дайджеста и карты контента (MOC) (Трек B4, часть 2).

Перенесены из ``kb_agent/cli/main.py``.
Регистрируются в ``kb_agent/cli/main.py`` как:

  kb-agent digest --period daily|weekly|all
  kb-agent moc [--topic <тема>] [--all]
"""

from __future__ import annotations

import typer

from kb_agent.config import load_config
from kb_agent.core.digest import build_digest, build_moc
from kb_agent.core.runtime_services import runtime_services
from kb_agent.storage.state import StateManager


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
        typer.echo(
            f"Ошибка [invalid_argument]: неизвестный --output {output!r} (vault|stdout|telegram)"
        )
        raise typer.Exit(code=2)
    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    llm = runtime_services.get_llm_client(config)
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


def moc_command(
    topic: str = typer.Option(
        None,
        "--topic",
        help="MOC только для одной темы -> vault/MOC/<тема>.md",
    ),
    all_topics: bool = typer.Option(
        False,
        "--all",
        help="MOC по каждой теме -> vault/MOC/<тема>.md",
    ),
) -> None:
    """Формирует карту контента (MOC); без флагов — общий vault/MOC.md."""
    if topic and all_topics:
        typer.echo("Ошибка [invalid_argument]: --topic и --all взаимоисключающи")
        raise typer.Exit(code=2)
    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    llm = runtime_services.get_llm_client(config)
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
