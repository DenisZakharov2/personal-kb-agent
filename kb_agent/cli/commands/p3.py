"""Команды P3: детектор противоречий и экспорт графа знаний.

Регистрируются на корневом приложении CLI:

  kb-agent detect-contradictions [--topic <тема>] [--json]
  kb-agent export-graph [--format json|obsidian] [--output <путь>] [--json]
"""

from __future__ import annotations

from pathlib import Path

import typer

from kb_agent.cli.output import output_json as _output_json
from kb_agent.config import load_config
from kb_agent.core.contradictions import ContradictionDetector
from kb_agent.core.graph import build_graph, write_graph_export
from kb_agent.processing.llm_client import LLMClient
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.commands.p3")


def summarize_sessions_command(
    min_new: int = typer.Option(
        None, "--min-new", help="Мин. новых фактов для суммаризации (по умолчанию из конфига)"
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Авто-суммаризация сессий агента с накопившимися фактами."""
    from kb_agent.core.memory import MemoryEngine
    from kb_agent.processing.llm_client import LLMClient

    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        threshold = (
            min_new
            if min_new is not None
            else int(getattr(config, "session_summary_min_messages", 20) or 0)
        )
        engine = MemoryEngine(state, llm=LLMClient(config))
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


def metrics_command(
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Показать метрики состояния базы (очередь, embeddings, память, LLM)."""
    from kb_agent.core.metrics import get_metrics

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


def watch_local_command(
    path: str = typer.Argument(..., help="Директория для наблюдения"),
    interval: int = typer.Option(60, "--interval", "-i", help="Интервал сканирования, секунд"),
    once: bool = typer.Option(False, "--once", help="Одно сканирование и выход"),
) -> None:
    """Наблюдать за папкой локальных файлов и импортировать изменения."""
    from kb_agent.sources.local_files import watch_local_files_source
    from kb_agent.sources.registry import normalize_source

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


def detect_contradictions_command(
    topic: str = typer.Option(None, "--topic", help="Проверять только эту тему"),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Найти противоречия между заметками темы и сохранить связи contradicts."""
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        detector = ContradictionDetector(state, LLMClient(config))
        report = detector.detect(topic=topic)
        if json_output:
            _output_json(report)
        else:
            typer.echo(
                f"Проверено заметок: {report['notes_checked']}, "
                f"найдено противоречий: {len(report['contradictions'])}"
            )
            for item in report["contradictions"]:
                typer.echo(f"- {item['note_id_1']} ↔ {item['note_id_2']}: {item['reason']}")
    finally:
        state.close()


def export_graph_command(
    output_format: str = typer.Option(
        "json", "--format", help="Формат экспорта: json или obsidian"
    ),
    output: str = typer.Option(
        None, "--output", "-o", help="Путь к файлу экспорта (по умолчанию vault/Graph/)"
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести результат в формате JSON"
    ),
) -> None:
    """Экспортировать граф знаний (заметки, связи, сущности) в файл."""
    if output_format not in ("json", "obsidian"):
        typer.echo(f"Ошибка: неизвестный формат {output_format!r} (json|obsidian)")
        raise typer.Exit(code=2)
    config = load_config()
    state = StateManager(config.db_file)
    try:
        state.init_db()
        if output:
            graph = build_graph(state)
            target = Path(output)
            target.parent.mkdir(parents=True, exist_ok=True)
            if output_format == "json":
                import json as _json

                target.write_text(
                    _json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            else:
                lines = ["# Граф знаний (экспорт)", ""]
                titles = {
                    n["id"]: n.get("title", n["id"]) for n in graph["nodes"] if n["type"] == "note"
                }
                outgoing: dict[str, list[dict]] = {}
                for edge in graph["edges"]:
                    outgoing.setdefault(edge["source"], []).append(edge)
                for node in graph["nodes"]:
                    label = node.get("title") or node.get("name") or node["id"]
                    lines.append(f"## {label} (`{node['id']}`)")
                    for edge in outgoing.get(node["id"], []):
                        target_id = edge["target"]
                        lines.append(
                            f"- {edge['type']}: [[{target_id}|{titles.get(target_id, target_id)}]]"
                        )
                    lines.append("")
                target.write_text("\n".join(lines), encoding="utf-8")
        else:
            target = write_graph_export(state, config.vault_dir, output_format)
        if json_output:
            _output_json({"format": output_format, "file_path": str(target)})
        else:
            typer.echo(f"Граф экспортирован: {target}")
    finally:
        state.close()
