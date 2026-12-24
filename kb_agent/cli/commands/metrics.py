"""Команды метрик, памяти и обслуживания (Трек B4, часть 2).

Перенесены из ``kb_agent/cli/commands/p3.py``.
Регистрируются в ``kb_agent/cli/main.py`` как:

  kb-agent metrics
  kb-agent cleanup-memories
  kb-agent summarize-sessions
  kb-agent watch-local <путь>
  kb-agent webui
"""

from __future__ import annotations

import typer

from kb_agent.cli.output import output_json as _output_json
from kb_agent.config import load_config
from kb_agent.core.metrics import get_metrics
from kb_agent.core.runtime_services import runtime_services
from kb_agent.sources.local_files import watch_local_files_source
from kb_agent.sources.registry import normalize_source
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.commands.metrics")


def metrics_command(
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Показать метрики состояния базы (очередь, embeddings, память, LLM)."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        metrics = get_metrics(state)
        if json_output:
            _output_json(metrics)
        else:
            for key, value in metrics.items():
                typer.echo(f"{key}: {value}")
    finally:
        state.close()


def cleanup_memories_command(
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Удалить истёкшие факты долговременной памяти агента."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        removed = state.cleanup_expired_memories()
        if json_output:
            _output_json({"removed": removed})
        else:
            typer.echo(f"Удалено истёкших фактов: {removed}")
    finally:
        state.close()


def summarize_sessions_command(
    min_new: int = typer.Option(
        None, "--min-new", help="Мин. новых фактов для суммаризации (по умолчанию из конфига)"
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Авто-суммаризация сессий агента с накопившимися фактами."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        threshold = (
            min_new
            if min_new is not None
            else int(getattr(config, "session_summary_min_messages", 20) or 0)
        )
        engine = MemoryEngine(state, llm=runtime_services.get_llm_client(config))
        summarized: list[str] = []
        for session in state.list_sessions():
            if engine.summarize_session_if_needed(
                str(session["session_id"]), min_new_messages=threshold
            ):
                summarized.append(str(session["session_id"]))
        if json_output:
            _output_json({"summarized": summarized, "min_new": threshold})
        else:
            typer.echo(f"Суммаризировано сессий: {len(summarized)}")
            for session_id in summarized:
                typer.echo(f"- {session_id}")
    finally:
        state.close()


def watch_local_command(
    path: str = typer.Argument(..., help="Директория для наблюдения"),
    interval: int = typer.Option(60, "--interval", "-i", help="Интервал сканирования, секунд"),
    once: bool = typer.Option(False, "--once", help="Одно сканирование и выход"),
) -> None:
    """Наблюдать за папкой локальных файлов и импортировать изменения."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        source_id, canonical_path, _stype = normalize_source("local_files", path)
        typer.echo(f"Наблюдение за {canonical_path} (интервал {interval}с, Ctrl+C — стоп)")
        watch_local_files_source(
            state,
            source_id,
            canonical_path,
            interval=interval,
            limit=0,
            max_iterations=1 if once else None,
        )
    finally:
        state.close()


def webui_command(
    host: str = typer.Option("127.0.0.1", "--host", help="Адрес (по умолчанию только localhost)"),
    port: int = typer.Option(8000, "--port", "-p", help="Порт"),
) -> None:
    """Запустить локальный Web UI базы знаний (extra webui)."""
    from kb_agent.webui.app import run_webui

    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        typer.echo(f"Web UI: http://{host}:{port}")
        run_webui(config=config, state=state, host=host, port=port)
    except RuntimeError as exc:
        typer.echo(f"Ошибка: {exc}")
        raise typer.Exit(code=1) from exc
    finally:
        state.close()


# Импортируем MemoryEngine здесь, чтобы не создавать циклических импортов на уровне модуля.
from kb_agent.core.memory import MemoryEngine
