"""Команда ``kb-agent graph deduplicate`` — нормализация сущностей графа (Трек D3).

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent graph deduplicate [--threshold 0.92 --auto-threshold 0.96]
"""

from __future__ import annotations

import typer

from kb_agent.config import load_config
from kb_agent.core.entity_resolution import EntityResolver
from kb_agent.storage.state import StateManager


def graph_deduplicate_command(
    threshold: float = typer.Option(
        0.92,
        "--threshold",
        help="Порог сходства для предложения слияния (review)",
    ),
    auto_threshold: float = typer.Option(
        0.96,
        "--auto-threshold",
        help="Порог сходства для автоматического слияния",
    ),
) -> None:
    """Находит и объединяет дубли сущностей графа знаний."""
    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    try:
        resolver = EntityResolver(state)
        result = resolver.find_duplicate_entities(
            threshold=threshold, auto_threshold=auto_threshold
        )

        auto = result.get("auto_merge", [])
        review = result.get("review", [])

        typer.echo(f"Найдено автоматических слияний: {len(auto)}, требуют проверки: {len(review)}")

        for item in auto:
            typer.echo(
                f"  AUTO {item['score']:.2f}: "
                f"{item['name_1']} ({item['entity_id_1']}) ↔ "
                f"{item['name_2']} ({item['entity_id_2']})"
            )
            resolver.merge_entities(item["entity_id_1"], item["entity_id_2"])

        for item in review:
            typer.echo(
                f"  REVIEW {item['score']:.2f}: "
                f"{item['name_1']} ({item['entity_id_1']}) ↔ "
                f"{item['name_2']} ({item['entity_id_2']})"
            )

        if not auto and not review:
            typer.echo("Дубли не найдены.")

    finally:
        state.close()
