"""Команда ``kb-agent capture`` — быстрый захват контента (Трек D4).

Принимает URL, локальный файл или свободный текст и ставит в raw_queue
или сохраняет как быструю текстовую заметку.

Регистрируется в ``kb_agent/cli/main.py`` как:

  kb-agent capture <target> [--now] [--topic ...]
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import typer

from kb_agent.config import AppConfig, load_config
from kb_agent.sources.local_files import _extract_text as _extract_local_text
from kb_agent.sources.registry import normalize_source
from kb_agent.sources.url_fetch import fetch_and_extract_url
from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import VaultManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, validate_public_url

logger = setup_logger("kb_agent.cli.commands.capture")

_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB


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

        # 1. URL — валидация, скачивание, извлечение контента, постановка в raw_queue.
        if target.startswith(("http://", "https://")):
            _capture_url(state, target, topic_list)
        # 2. Локальный файл — чтение через _extract_text и постановка в raw_queue.
        elif Path(target).exists() and Path(target).is_file():
            _capture_file(state, Path(target), topic_list)
        # 3. Иначе — свободный текст как быстрая заметка с .md-файлом в vault.
        else:
            _capture_text(state, config, target, topic_list)

        if now:
            _process_now(state, config)

    finally:
        state.close()


def _capture_url(state: StateManager, url: str, topic: list[str]) -> None:
    """Скачивает URL, извлекает текст и ставит в raw_queue с валидным raw_hash."""
    try:
        validate_public_url(url, resolve_dns=False)
    except UnsafeURLError as exc:
        typer.echo(f"Ошибка валидации URL: {exc}")
        raise typer.Exit(code=1)

    # Нормализуем source_id по URL (telegram/youtube/web и т.д.).
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "youtube" in host or "youtu.be" in host:
        source_type = "youtube"
    elif "t.me" in host or "telegram" in host:
        source_type = "telegram"
    else:
        source_type = "web"

    try:
        norm_source_id, _, _ = normalize_source(source_type, url)
    except ValueError:
        norm_source_id = source_type

    external_id = parsed.netloc + parsed.path
    # Проверка дублей по norm_source_id (а не по source_type), чтобы разные
    # типы источников не коллизировали на одинаковом external_id.
    if state.get_queue_item_by_external(norm_source_id, external_id) is not None:
        typer.echo(f"URL уже в очереди: {url}")
        return

    # Извлекаем контент через общую helper-функцию (SSRF-защита, профильные
    # коллекторы для YouTube/Telegram — через safe_fetch_bytes внутри).
    try:
        extracted = fetch_and_extract_url(url)
    except UnsafeURLError as exc:
        typer.echo(f"Ошибка SSRF-валидации URL: {exc}")
        raise typer.Exit(code=1)
    except RuntimeError as exc:
        # При ошибке скачивания/извлечения сообщаем пользователю и НЕ кладем
        # текст ошибки в raw_queue на суммаризацию LLM.
        typer.echo(f"Не удалось извлечь контент из URL: {exc}")
        raise typer.Exit(code=1)

    title = extracted["title"] or url
    if topic:
        title = ",".join(topic)

    canonical_url = extracted["canonical_url"]
    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=extracted["external_id"],
        canonical_url=canonical_url,
        title=title,
        raw_text=extracted["raw_text"],
        raw_hash=extracted["raw_hash"],
    )
    if queue_id is None:
        typer.echo("URL уже существует в очереди (дубликат raw_hash)")
        return
    typer.echo(
        f"URL поставлен в очередь на индексацию\n"
        f"queue_id: {queue_id}\nисточник: {extracted['source_type']}\nURL: {url}"
    )


def _capture_file(state: StateManager, path: Path, topic: list[str]) -> None:
    """Читает локальный файл через _extract_text и ставит в raw_queue."""
    from kb_agent.sources.registry import normalize_source

    if path.stat().st_size > _MAX_FILE_BYTES:
        typer.echo(f"Файл слишком большой (>20 МБ): {path}")
        raise typer.Exit(code=1)

    try:
        content = _extract_local_text(path)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Не удалось прочитать файл {path}: {exc}")
        raise typer.Exit(code=1)

    external_id = str(path.resolve())
    norm_source_id, _, _ = normalize_source("local_files", str(path))
    # Проверка дублей по norm_source_id.
    if state.get_queue_item_by_external(norm_source_id, external_id) is not None:
        typer.echo(f"Файл уже в очереди: {path}")
        return

    title = path.stem
    raw_hash = hashlib.sha256((title + content).encode("utf-8")).hexdigest()

    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=external_id,
        canonical_url=str(path.resolve()),
        title=",".join(topic) if topic else title,
        raw_text=content,
        raw_hash=raw_hash,
    )
    if queue_id is None:
        typer.echo("Файл уже существует в очереди (дубликат)")
        return
    typer.echo(f"Файл поставлен в очередь на индексацию\nqueue_id: {queue_id}\nфайл: {path}")


def _capture_text(
    state: StateManager, config: AppConfig, text: str, topic: list[str]
) -> None:
    """Сохраняет свободный текст как быструю текстовую заметку с .md-файлом в vault.

    Заголовок синхронизирован между .md-файлом и записью в SQLite (единая
    переменная ``title``).
    """
    import uuid

    raw_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    external_id = f"capture-text-{raw_hash[:16]}"

    # Дедупликация через существующую заметку в БД.
    existing = state.get_note_by_external("capture_text", external_id)
    if existing is not None:
        typer.echo("Текст уже захвачен (дубликат)")
        return

    topic_str = ",".join(topic) if topic else "Capture"
    note_id = f"capture-{uuid.uuid4().hex[:12]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    title = f"Capture {now_iso[:16]}"

    vault = VaultManager(config, state)
    file_path = vault.write_note(
        note_id=note_id,
        source_id="capture_text",
        source_type="capture_text",
        external_id=external_id,
        canonical_url=None,
        published_at=None,
        received_at=now_iso,
        title=title,
        tags="capture",
        topic=topic_str,
        content=text,
    )

    state.index_note(
        note_id=note_id,
        title=title,
        tags="capture",
        topic=topic_str,
        content=text,
        source_id="capture_text",
        external_id=external_id,
        canonical_url=None,
        file_path=str(file_path),
        content_hash=raw_hash,
        is_private=0,
        is_archived=0,
    )
    typer.echo(
        f"Текст сохранён как заметку\nnote_id: {note_id}\nтема: {topic_str}\nфайл: {file_path}"
    )


def _process_now(state: StateManager, config: Any) -> None:
    """Обрабатывает элементы очереди через Pipeline (без полного сбора источников)."""
    from kb_agent.processing.pipeline import Pipeline

    pipeline = Pipeline(config=config)
    try:
        pipeline.state.init_db()
        digest = pipeline._process_queue()
        # Обновляем каталог после обработки очереди.
        try:
            catalog_path = pipeline.catalog.generate()
            logger.info("Каталог обновлён: %s", catalog_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Каталог не обновлён: %s", exc)
    finally:
        pipeline.close()

    typer.echo("Очередь обработана через Pipeline._process_queue()")
    if digest:
        for key in ("created", "updated", "skipped", "failed"):
            val = digest.get(key, 0)
            if val:
                typer.echo(f"  {key}: {val}")
