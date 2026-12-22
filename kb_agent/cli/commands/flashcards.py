"""Команда ``kb-agent flashcards`` — экспорт карточек повторения (Трек D5).

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent flashcards export --format anki|markdown [--out <файл>]
"""

from __future__ import annotations

from pathlib import Path

import typer

from kb_agent.config import load_config
from kb_agent.core.flashcards import export_anki, export_markdown, select_flashcards
from kb_agent.storage.state import StateManager

flashcards_app = typer.Typer(help="Экспорт карточек повторения (Active Recall)")


@flashcards_app.command(name="export")
def flashcards_export(
    format: str = typer.Option(
        "markdown",
        "--format",
        "-f",
        help="Формат экспорта: anki или markdown",
    ),
    out: Path | None = typer.Option(  # noqa: B008
        None,
        "--out",
        "-o",
        help="Путь к выходному файлу (по умолчанию stdout)",
    ),
    min_confidence: float = typer.Option(
        0.8,
        "--min-confidence",
        help="Минимальный confidence для key_claims",
    ),
    min_feedback: int | None = typer.Option(
        None,
        "--min-feedback",
        help="Минимальная оценка feedback (1-5)",
    ),
    include_private: bool = typer.Option(
        False,
        "--include-private",
        help="Включать приватные заметки",
    ),
) -> None:
    """Экспортирует карточки повторения в формат Anki или Markdown."""
    if format not in ("anki", "markdown"):
        typer.echo(f"Неизвестный формат: {format}. Допустимо: anki, markdown")
        raise typer.Exit(code=1)

    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    try:
        cards = select_flashcards(
            state,
            min_confidence=min_confidence,
            min_feedback=min_feedback,
            include_private=include_private,
        )

        if format == "anki":
            text = export_anki(cards)
        else:
            text = export_markdown(cards)

        if out:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            typer.echo(f"Экспортировано {len(cards)} карточек в {out} (формат: {format})")
        else:
            typer.echo(text)

    finally:
        state.close()
