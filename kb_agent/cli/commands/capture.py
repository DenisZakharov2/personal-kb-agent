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

from kb_agent.config import load_config
from kb_agent.sources.local_files import _extract_text as _extract_local_text
from kb_agent.sources.web import extract_web_page
from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import VaultManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, safe_fetch_bytes, validate_public_url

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
            _capture_text(state, target, topic_list)

        if now:
            _process_now(state, config)

    finally:
        state.close()


def _capture_url(state: StateManager, url: str, topic: list[str]) -> None:
    """Скачивает URL, извлекает текст и ставит в raw_queue с валидным raw_hash."""
    from urllib.parse import urlparse

    from kb_agent.sources.registry import normalize_source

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

    norm_source_id, _, _ = normalize_source(source_type, url)

    # Скачиваем и извлекаем контент через safe_fetch_bytes + extract_web_page.
    # Для YouTube/Telegram страница может не содержать извлекаемого текста —
    # в этом случае пишем заглушку с уникальным хешем URL, чтобы raw_hash
    # не был пустым (UNIQUE-ограничение) и raw_text не отбрасывался Relevance Gate.
    raw_text = ""
    title = url
    try:
        raw_bytes, final_url, _encoding = safe_fetch_bytes(
            url,
            timeout=30.0,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) kb-agent/0.7.0"},
        )
        page = extract_web_page(raw_bytes.decode("utf-8", errors="replace"), final_url)
        raw_text = str(page.get("text") or "").strip()
        title = str(page.get("title") or url).strip()
        if not raw_text:
            raw_text = f"Захват URL: {url}\n\n(Контент не извлечён автоматически — требуется ручная обработка.)"
            title = url
    except (UnsafeURLError, Exception) as exc:  # noqa: BLE001
        logger.debug("Не удалось извлечь контент для %s: %s", url, exc)
        raw_text = f"Захват URL: {url}\n\n(Ошибка извлечения: {exc})"
        title = url

    raw_hash = hashlib.sha256((title + raw_text).encode("utf-8")).hexdigest()
    canonical_url = str(parsed.geturl())

    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=external_id,
        canonical_url=canonical_url,
        title=",".join(topic) if topic else title,
        raw_text=raw_text,
        raw_hash=raw_hash,
    )
    if queue_id is None:
        typer.echo("URL уже существует в очереди (дубликат)")
        return
    typer.echo(
        f"URL поставлен в очередь на индексацию\n"
        f"queue_id: {queue_id}\nисточник: {source_type}\nURL: {url}"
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
    if state.get_queue_item_by_external("local_files", external_id) is not None:
        typer.echo(f"Файл уже в очереди: {path}")
        return

    norm_source_id, _, _ = normalize_source("local_files", str(path))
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


def _capture_text(state: StateManager, text: str, topic: list[str]) -> None:
    """Сохраняет свободный текст как быструю текстовую заметку с .md-файлом в vault."""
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

    config = load_config()
    vault = VaultManager(config, state)
    file_path = vault.write_note(
        note_id=note_id,
        source_id="capture_text",
        source_type="capture_text",
        external_id=external_id,
        canonical_url=None,
        published_at=None,
        received_at=now_iso,
        title=f"Capture {now_iso[:16]}",
        tags="capture",
        topic=topic_str,
        content=text,
    )

    state.index_note(
        note_id=note_id,
        title=f"Capture {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}",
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
