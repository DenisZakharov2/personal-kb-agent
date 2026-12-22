"""CLI-команды проактивных инсайтов и контекстов проектов (v0.7.0).

Команды:
  kb-agent insights                  — пассивный отчёт по темам и связям (обратная совместимость)
  kb-agent insights config ...       — настройка пресета, каналов, триггеров и порогов
  kb-agent projects list|add|pause|archive — управление контекстами проектов
"""

from __future__ import annotations

import typer

from kb_agent.cli.commands.ask import insights_command as _passive_insights_command
from kb_agent.cli.output import output_json as _output_json
from kb_agent.config import load_config
from kb_agent.storage.proactive import (
    VALID_CHANNELS,
    VALID_PRESETS,
    VALID_TRIGGERS,
)
from kb_agent.storage.state import StateManager

insights_app = typer.Typer(
    help="Проактивные и аналитические инсайты по базе знаний",
    invoke_without_command=True,
)
projects_app = typer.Typer(help="Управление активными проектами для проактивных инсайтов")


@insights_app.callback()
def insights_root(
    ctx: typer.Context,
    json_output: bool = typer.Option(
        False,
        "--json",
        "-j",
        help="Вывести пассивный отчёт инсайтов в JSON (если подкоманда не указана)",
    ),
) -> None:
    """Показать инсайты или выполнить подкоманду (config/scan/list/ack)."""
    if ctx.invoked_subcommand is None:
        _passive_insights_command(json_output=json_output)


def _split_csv(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [part.strip() for part in value.split(",") if part.strip()]


@insights_app.command("config")
def insights_config(
    preset: str | None = typer.Option(
        None,
        "--preset",
        help=f"Пресет активности: {', '.join(VALID_PRESETS)}",
    ),
    channels: str | None = typer.Option(
        None,
        "--channels",
        help=f"Каналы доставки через запятую: {', '.join(VALID_CHANNELS)}",
    ),
    triggers: str | None = typer.Option(
        None,
        "--triggers",
        help=f"Триггеры через запятую: {', '.join(VALID_TRIGGERS)}",
    ),
    threshold: float | None = typer.Option(
        None,
        "--threshold",
        help="Базовый порог чувствительности (0.40..0.95)",
    ),
    max_per_day: int | None = typer.Option(
        None,
        "--max-per-day",
        help="Максимум инсайтов в день (0..20)",
    ),
    max_per_project_week: int | None = typer.Option(
        None,
        "--max-per-project-week",
        help="Максимум инсайтов на проект в неделю (0..20)",
    ),
    cooldown_days: int | None = typer.Option(
        None,
        "--cooldown-days",
        help="Cooldown триггера в днях (1..60)",
    ),
    show: bool = typer.Option(
        False,
        "--show",
        help="Показать текущие настройки без изменений",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        "-j",
        help="Вывести результат в JSON",
    ),
) -> None:
    """Показать или обновить настройки проактивных авто-инсайтов."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        has_updates = any(
            v is not None
            for v in (
                preset,
                channels,
                triggers,
                threshold,
                max_per_day,
                max_per_project_week,
                cooldown_days,
            )
        )
        if show or not has_updates:
            settings = state.proactive.get_settings()
        else:
            try:
                settings = state.proactive.configure_settings(
                    preset=preset,
                    delivery_channels=_split_csv(channels),
                    enabled_triggers=_split_csv(triggers),
                    default_threshold=threshold,
                    max_per_day=max_per_day,
                    max_per_project_week=max_per_project_week,
                    cooldown_days=cooldown_days,
                    onboarding_completed=True,
                )
            except ValueError as exc:
                typer.echo(f"Ошибка валидации: {exc}", err=True)
                raise typer.Exit(code=1) from exc

        payload = {
            "global_enabled": config.proactive_insights_enabled,
            **settings,
        }
        if json_output:
            _output_json(payload)
            return

        typer.echo("Настройки проактивных авто-инсайтов:")
        typer.echo(f"  Глобальный флаг (env): {config.proactive_insights_enabled}")
        typer.echo(f"  Включено (БД):         {settings['enabled']}")
        typer.echo(f"  Пресет:                {settings['preset']}")
        typer.echo(f"  Каналы:                {', '.join(settings['delivery_channels']) or '—'}")
        typer.echo(f"  Триггеры:              {', '.join(settings['enabled_triggers']) or '—'}")
        typer.echo(f"  Порог:                 {settings['default_threshold']:.2f}")
        typer.echo(
            f"  Лимиты:                {settings['max_per_day']}/день, "
            f"{settings['max_per_project_week']}/проект в неделю"
        )
        typer.echo(
            f"  Cooldown / окно:       {settings['cooldown_days']} дн. / "
            f"{settings['window_days']} дн."
        )
    finally:
        state.close()


@projects_app.command("list")
def projects_list(
    status: str | None = typer.Option(
        None,
        "--status",
        help="Фильтр по статусу: active, paused, archived",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        "-j",
        help="Вывести список проектов в JSON",
    ),
) -> None:
    """Показать список отслеживаемых проектов."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        projects = state.proactive.list_projects(status=status)
        if json_output:
            safe_projects = [
                {k: v for k, v in p.items() if k != "embedding_blob"} for p in projects
            ]
            _output_json({"projects": safe_projects})
            return
        if not projects:
            typer.echo("Проекты не заданы. Добавьте проект: kb-agent projects add ...")
            return
        for p in projects:
            typer.echo(
                f"- [{p['status']}] {p['slug']} (P{p['priority']}): {p['title']} — {p['goal']}"
            )
            if p["chosen_approach"]:
                typer.echo(f"    Путь: {'; '.join(p['chosen_approach'])}")
            if p["known_risks"]:
                typer.echo(f"    Риски: {'; '.join(p['known_risks'])}")
    finally:
        state.close()


@projects_app.command("add")
def projects_add(
    slug: str = typer.Option(..., "--slug", help="Уникальный slug проекта"),
    title: str = typer.Option(..., "--title", help="Название проекта"),
    goal: str = typer.Option(..., "--goal", help="Цель проекта"),
    approach: list[str] = typer.Option(
        [], "--approach", help="Выбранный путь / стек (можно указать несколько раз)"
    ),
    risk: list[str] = typer.Option(
        [], "--risk", help="Известный риск / проблема (можно указать несколько раз)"
    ),
    question: list[str] = typer.Option(
        [], "--question", help="Открытый вопрос проекта (можно указать несколько раз)"
    ),
    constraint: list[str] = typer.Option(
        [], "--constraint", help="Жёсткое ограничение (можно указать несколько раз)"
    ),
    entity: list[str] = typer.Option(
        [], "--entity", help="Ключевая сущность (можно указать несколько раз)"
    ),
    topic: list[str] = typer.Option(
        [], "--topic", help="Связанная тема проекта (можно указать несколько раз)"
    ),
    priority: int = typer.Option(2, "--priority", min=1, max=3, help="Приоритет (1..3)"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывести результат в JSON"),
) -> None:
    """Создать или обновить контекст проекта."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        project = state.proactive.upsert_project(
            slug=slug,
            title=title,
            goal=goal,
            chosen_approach=approach,
            known_risks=risk,
            open_questions=question,
            constraints=constraint,
            key_entities=entity,
            related_topics=topic,
            priority=priority,
        )
        if json_output:
            _output_json({k: v for k, v in project.items() if k != "embedding_blob"})
            return
        typer.echo(f"Проект сохранён: {project['slug']} ({project['title']})")
    finally:
        state.close()


@projects_app.command("pause")
def projects_pause(
    slug: str = typer.Argument(..., help="Slug проекта"),
) -> None:
    """Поставить проект на паузу."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        if not state.proactive.set_project_status(slug, "paused"):
            typer.echo(f"Проект не найден: {slug}", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"Проект поставлен на паузу: {slug}")
    finally:
        state.close()


@projects_app.command("archive")
def projects_archive(
    slug: str = typer.Argument(..., help="Slug проекта"),
) -> None:
    """Архивировать проект."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        if not state.proactive.set_project_status(slug, "archived"):
            typer.echo(f"Проект не найден: {slug}", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"Проект архивирован: {slug}")
    finally:
        state.close()
