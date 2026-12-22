"""Команда ``kb-agent capture`` — быстрый захват контента (Трек D4).

Принимает URL, локальный файл или свободный текст и ставит в raw_queue
или сохраняет как быструю текстовую заметку.

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent capture <target> [--now] [--topic ...]
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from kb_agent.config import load_config
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, validate_public_url

logger = setup_logger("kb_agent.cli.commands.capture")


def capture_command(
    target: str = typer.Argument(..., help="URL, путь к файлу или текст для захвата"),
    now: bool = typer.Option(
        False,
        "--now",
        "-n",
        help="Сразу обработать элемент через Pipeline до готовой заметки",
    ),
    topic: list[str] | None = typer.Option(  # noqa: B008
        None,
        "--topic",
        "-t",
        help="Тема(ы) для захваченного материала",
    ),
) -> None:
    """Быстрый захват контента: URL, файл или текст в raw_queue."""
    topic_list = topic or []
    config = load_config()
    state = StateManager(config.db_file)
    state.init_db()
    try:
        target = target.strip()

        # 1. URL — валидация и постановка в raw_queue.
        if target.startswith(("http://", "https://")):
            _capture_url(state, target, topic_list)
        # 2. Локальный файл — чтение и постановка в raw_queue.
        elif Path(target).exists() and Path(target).is_file():
            _capture_file(state, Path(target), topic_list)
        # 3. Иначе — свободный текст как быстрая заметка.
        else:
            _capture_text(state, target, topic_list)

        if now:
            _process_now(state, config)

    finally:
        state.close()


def _capture_url(state: StateManager, url: str, topic: list[str]) -> None:
    """Валидирует URL и ставит в raw_queue."""
    from urllib.parse import urlparse

    try:
        validate_public_url(url, resolve_dns=False)
    except UnsafeURLError as exc:
        typer.echo(f"Ошибка валидации URL: {exc}")
        raise typer.Exit(code=1)

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "youtube" in host or "youtu.be" in host:
        source_type = "youtube"
    elif "t.me" in host or "telegram" in host:
        source_type = "telegram"
    else:
        source_type = "web"

    external_id = parsed.netloc + parsed.path
    if state.get_queue_item_by_external(source_type, external_id) is not None:
        typer.echo(f"URL уже в очереди: {url}")
        return

    from kb_agent.sources.registry import normalize_source

    norm_source_id, _, _ = normalize_source(source_type, url)

    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=external_id,
        canonical_url=url,
        title=",".join(topic) if topic else url,
        raw_text="",
        raw_hash="",
    )
    if queue_id is None:
        typer.echo("URL уже существует в очереди (дубликат)")
        return
    typer.echo(
        f"URL поставлен в очередь на индексацию\n"
        f"queue_id: {queue_id}\nисточник: {source_type}\nURL: {url}"
    )


def _capture_file(state: StateManager, path: Path, topic: list[str]) -> None:
    """Читает локальный файл и ставит в raw_queue."""
    from kb_agent.sources.registry import normalize_source

    content = path.read_text(encoding="utf-8", errors="replace")
    external_id = str(path.resolve())
    if state.get_queue_item_by_external("local_files", external_id) is not None:
        typer.echo(f"Файл уже в очереди: {path}")
        return

    norm_source_id, _, _ = normalize_source("local_files", str(path))
    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=external_id,
        canonical_url=str(path.resolve()),
        title=",".join(topic) if topic else path.name,
        raw_text=content,
        raw_hash="",
    )
    if queue_id is None:
        typer.echo("Файл уже существует в очереди (дубликат)")
        return
    typer.echo(f"Файл поставлен в очередь на индексацию\nqueue_id: {queue_id}\nфайл: {path}")


def _capture_text(state: StateManager, text: str, topic: list[str]) -> None:
    """Сохраняет свободный текст как быструю текстовую заметку."""
    import hashlib
    from datetime import datetime, timezone

    raw_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    external_id = f"capture-text-{raw_hash[:16]}"
    if state.get_queue_item_by_external("capture_text", external_id) is not None:
        typer.echo("Текст уже захвачен (дубликат)")
        return

    topic_str = ",".join(topic) if topic else "Capture"
    note_id = f"capture-{external_id[:12]}"
    state.index_note(
        note_id=note_id,
        title=f"Capture {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}",
        tags="capture",
        topic=topic_str,
        content=text,
        source_id="capture_text",
        external_id=external_id,
        canonical_url=None,
        file_path=None,
        content_hash=raw_hash,
        is_private=0,
        is_archived=0,
    )
    typer.echo(f"Текст сохранён как заметка\nnote_id: {note_id}\nтема: {topic_str}")


def _process_now(state: StateManager, config: Any) -> None:
    """Сразу обрабатывает элементы очереди через Pipeline."""
    from kb_agent.processing.pipeline import Pipeline

    pipeline = Pipeline(config=config)
    result = pipeline.run()
    typer.echo("Очередь обработана через Pipeline.run()")
    if result.get("collection"):
        for src, stats in result["collection"].items():
            typer.echo(f"  {src}: {stats}")
