"""Команда ``kb-agent sync`` — двусторонняя синхронизация с Obsidian Vault (Трек D1).

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent sync [--watch --interval 5]
"""

from __future__ import annotations

import typer

from kb_agent.config import load_config
from kb_agent.core.vault_sync import VaultSynchronizer
from kb_agent.storage.state import StateManager


def sync_command(
    watch: bool = typer.Option(
        False,
        "--watch",
        "-w",
        help="Режим наблюдения: повторять синк каждые --interval секунд",
    ),
    interval: int = typer.Option(
        5,
        "--interval",
        "-i",
        help="Интервал синхронизации в режиме --watch (секунды)",
    ),
) -> None:
    """Синхронизировать Obsidian vault с базой знаний (и обратно)."""
    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    try:
        syncer = VaultSynchronizer(config, state)
        if watch:
            syncer.sync_watch(interval=interval)
        else:
            stats = syncer.sync()
            typer.echo(
                f"Синхронизация завершена: "
                f"обработано={stats['processed']}, "
                f"обновлено={stats['updated']}, "
                f"добавлено={stats['added']}, "
                f"архивировано={stats['archived']}, "
                f"пропущено={stats['skipped']}"
            )
    finally:
        state.close()
