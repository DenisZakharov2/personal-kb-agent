"""Команда ``kb-agent graph deduplicate`` — нормализация сущностей графа (Трек D3).

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent graph deduplicate [--threshold 0.92 --auto-threshold 0.96] [--dry-run]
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
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Не применять слияния, только показать что бы было сделано",
    ),
) -> None:
    """Находит и объединяет дубли сущностей граф знаний с отслеживанием уже слитых ID."""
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

        # Отслеживаем уже слитые ID через карту редиректов merged_into (union-find idée),
        # чтобы не сливать сущность дважды через цепочку дублей.
        merged_into: dict[str, str] = {}

        def _resolve_root(eid: str) -> str:
            seen = []
            cur = eid
            while cur in merged_into and merged_into[cur] != cur:
                seen.append(cur)
                cur = merged_into[cur]
            for s in seen:
                merged_into[s] = cur
            return cur

        typer.echo(f"Найдено автоматических слияний: {len(auto)}, требуют проверки: {len(review)}")

        for item in auto:
            e1 = _resolve_root(item["entity_id_1"])
            e2 = _resolve_root(item["entity_id_2"])
            if e1 == e2:
                continue
            typer.echo(
                f"  AUTO {item['score']:.2f}: "
                f"{item['name_1']} ({e1}) ↔ {item['name_2']} ({e2})"
            )
            if not dry_run:
                resolver.merge_entities(e1, e2)
            merged_into[e2] = e1

        for item in review:
            e1 = _resolve_root(item["entity_id_1"])
            e2 = _resolve_root(item["entity_id_2"])
            if e1 == e2:
                continue
            typer.echo(
                f"  REVIEW {item['score']:.2f}: "
                f"{item['name_1']} ({e1}) ↔ {item['name_2']} ({e2})"
            )

        if dry_run:
            typer.echo("(Режим dry-run: слияния не применены.)")
        elif not auto and not review:
            typer.echo("Дубли не найдены.")

    finally:
        state.close()
