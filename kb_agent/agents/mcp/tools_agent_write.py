"""Инструменты агентской записи знаний и срочного захвата (Трек C4).

Обработчики:
- ``kb_draft_note`` — DIRECT_WRITE, пишет в vault/Drafts/ (path-traversal защита)
- ``kb_append_to_note`` — PENDING_WRITE, создаёт pending_change с diff-превью
- ``kb_link_notes`` — DIRECT_WRITE (rate-limited), пишет в note_links
- ``kb_ingest_url`` — DIRECT_WRITE (rate-limited), SSRF-валидация, raw_queue
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.sources.registry import normalize_source
from kb_agent.sources.url_fetch import fetch_and_extract_url
from kb_agent.storage.pending import PendingManager
from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import atomic_write_text
from kb_agent.utils.frontmatter import sanitize_frontmatter
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, validate_public_url
from kb_agent.utils.slug import slugify

logger = setup_logger("kb_agent.mcp.tools_agent_write")


class DraftNoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=200, description="Заголовок черновика")
    topic: str = Field(default="Drafts", description="Тема черновика")
    content: str = Field(..., min_length=1, description="Содержимое черновика")
    tags: list[str] = Field(default=[], description="Теги")
    source_note_ids: list[str] = Field(default=[], description="Исходные note_id")


class AppendToNoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_id: str = Field(..., description="Идентификатор целевой заметки")
    section_title: str = Field(..., description="Заголовок добавляемой секции")
    content: str = Field(..., min_length=1, description="Содержимое для добавления")


class LinkNotesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_note_id: str = Field(..., description="Исходная заметка")
    target_note_id: str = Field(..., description="Целевая заметка")
    link_type: str = Field(
        ...,
        description="Тип связи: related, supports, contradicts, extends",
    )


class IngestUrlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., description="URL для добавления в очередь")
    topic_hint: str | None = Field(default=None, max_length=200, description="Подсказка темы")


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


def _is_within_drafts(file_path: Path, vault_dir: Path) -> bool:
    """Проверяет, что путь находится строго внутри vault/Drafts/."""
    drafts_dir = (vault_dir / "Drafts").resolve()
    resolved = file_path.resolve()
    return resolved.is_relative_to(drafts_dir)


@register_tool(
    name="kb_draft_note",
    description="Создаёт Markdown-черновик строго в vault/Drafts/ (не перезаписывает существующие файлы).",
    tier=ToolTier.DIRECT_WRITE,
    input_model=DraftNoteInput,
)
def kb_draft_note_handler(_ctx: Any, args: DraftNoteInput) -> Any:
    config, state, _llm = _get_env()
    vault_dir = Path(config.vault_dir)
    drafts_dir = vault_dir / "Drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)

    # Безопасное имя файла.
    safe_title = slugify(args.title) or "draft"
    candidate = drafts_dir / f"{safe_title}.md"

    # Не перезаписываем существующие файлы — добавляем суффикс -2, -3, ...
    if candidate.exists():
        for i in range(2, 100):
            candidate = drafts_dir / f"{safe_title}-{i}.md"
            if not candidate.exists():
                # Path traversal защита: проверяем каждого кандидата.
                if not _is_within_drafts(candidate, vault_dir):
                    return _error_result("forbidden", "Путь вне vault/Drafts/")
                break
        else:
            return _error_result("internal_error", "Не удалось найти свободное имя файла")
    if not _is_within_drafts(candidate, vault_dir):
        return _error_result("forbidden", "Путь вне vault/Drafts/")

    note_id = f"draft-{candidate.stem}"

    # Frontmatter черновика (с note_id для сквозной идентификации файла и БД).
    frontmatter = {
        "note_id": note_id,
        "title": args.title,
        "topic": args.topic,
        "tags": args.tags,
        "status": "draft",
        "created_by": "agent",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_note_ids": args.source_note_ids,
    }
    frontmatter_text = sanitize_frontmatter(
        yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False)
    )
    full_text = f"---\n{frontmatter_text}\n---\n\n{args.content}\n"

    try:
        atomic_write_text(candidate, full_text, backup=False)
    except Exception as exc:  # pragma: no cover - защита от ошибок ФС
        logger.exception("Не удалось записать черновик")
        return _error_result("internal_error", f"Ошибка записи черновика: {exc}")

    # Индексируем в БД с topic="Drafts" и валидным content_hash.
    try:
        content_hash = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
        state.index_note(
            note_id=note_id,
            title=args.title,
            tags=",".join(args.tags),
            topic="Drafts",
            content=args.content,
            source_id="agent_ingest",
            external_id=note_id,
            canonical_url=None,
            file_path=str(candidate),
            content_hash=content_hash,
            is_private=0,
            is_archived=0,
        )
    except Exception:
        logger.exception("Не удалось проиндексировать черновик в БД")

    return _ok_text(
        f"Черновик сохранён: {candidate}\n"
        f"note_id: {note_id}\n"
        f"Статус: draft (требует ревью человека перед публикацией)"
    )


@register_tool(
    name="kb_append_to_note",
    description="Создаёт pending-запрос на добавление секции к существующей заметке (требует подтверждения человека).",
    tier=ToolTier.PENDING_WRITE,
    input_model=AppendToNoteInput,
)
def kb_append_to_note_handler(_ctx: Any, args: AppendToNoteInput) -> Any:
    config, state, _llm = _get_env()
    note_id = args.note_id.strip()
    if not note_id:
        return _error_result("invalid_argument", "Поле 'note_id' обязательно")

    note = state.get_note(note_id)
    if note is None:
        return _error_result("not_found", f"Заметка не найдена: {note_id}")
    if note.get("is_private"):
        return _error_result("forbidden", "Приватные заметки недоступны для дополнения")

    # Строим diff-превью.
    existing_content = note.get("content") or note.get("raw_content") or ""
    new_section = f"\n## {args.section_title}\n\n{args.content}\n"
    diff_preview = f"--- a/note:{note_id}\n+++ b/note:{note_id}\n@@\n {existing_content[-200:]}\n+{new_section}"

    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="append_note",
        entity_type="note",
        entity_id=note_id,
        parameters={
            "note_id": note_id,
            "section_title": args.section_title,
            "content": args.content,
        },
        diff=diff_preview,
        created_by="mcp:kb_append_to_note",
    )

    return _ok_text(
        f"## Pending-запрос на добавление секции в заметку\n"
        f"change_id: {change_id}\n"
        f"note_id: {note_id}\n"
        f"section: {args.section_title}\n"
        f"\nСтатус: pending (ожидает подтверждения)\n"
        f"Чтобы применить, выполните: `kb-agent confirm {change_id}`."
    )


@register_tool(
    name="kb_link_notes",
    description="Фиксирует смысловую связь между двумя заметками (related/supports/contradicts/extends).",
    tier=ToolTier.DIRECT_WRITE,
    input_model=LinkNotesInput,
)
def kb_link_notes_handler(_ctx: Any, args: LinkNotesInput) -> Any:
    _config, state, _llm = _get_env()
    source_id = args.source_note_id.strip()
    target_id = args.target_note_id.strip()
    link_type = args.link_type.strip().lower()

    if not source_id or not target_id:
        return _error_result("invalid_argument", "source_note_id и target_note_id обязательны")
    if source_id == target_id:
        return _error_result(
            "invalid_argument", "source_note_id и target_note_id должны различаться"
        )
    if link_type not in ("related", "supports", "contradicts", "extends"):
        return _error_result(
            "invalid_argument",
            f"Недопустимый link_type: {link_type}. Допустимо: related, supports, contradicts, extends",
        )

    source_note = state.get_note(source_id)
    target_note = state.get_note(target_id)
    if source_note is None or target_note is None:
        return _error_result("not_found", "Одна из заметок не найдена")
    if source_note.get("is_private") or target_note.get("is_private"):
        return _error_result("forbidden", "Приватные заметки недоступны для связывания")

    try:
        state.add_link(source_id, target_id, link_type)
    except Exception as exc:
        logger.exception("Не удалось создать связь между заметками")
        return _error_result("internal_error", f"Ошибка создания связи: {exc}")

    return _ok_text(f"Связь создана: {source_id} --[{link_type}]--> {target_id}")


@register_tool(
    name="kb_ingest_url",
    description="Ставит URL в raw_queue на суммаризацию и индексацию (SSRF-валидация).",
    tier=ToolTier.DIRECT_WRITE,
    input_model=IngestUrlInput,
)
def kb_ingest_url_handler(_ctx: Any, args: IngestUrlInput) -> Any:
    _config, state, _llm = _get_env()
    url = args.url.strip()

    # SSRF-валидация через net_security.
    try:
        validate_public_url(url)
    except UnsafeURLError as exc:
        return _error_result("validation_error", str(exc))

    # Определяем source_type и нормализуем source_id по URL.
    from kb_agent.sources.url_fetch import (
        _is_telegram,
        _is_youtube,
        build_url_external_id,
    )

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if _is_youtube(host):
        source_type = "youtube"
    elif _is_telegram(host):
        source_type = "telegram"
    else:
        source_type = "web"

    try:
        norm_source_id, _, _ = normalize_source(source_type, url)
    except ValueError:
        norm_source_id = source_type

    external_id = build_url_external_id(url)
    # Проверка дублей по norm_source_id (а не по хардкоду "web"), до скачивания.
    if state.get_queue_item_by_external(norm_source_id, external_id) is not None:
        return _error_result("invalid_argument", f"URL уже в очереди: {url}")

    # Полноценное извлечение контента (переиспользует общую helper-функцию из
    # capture.py, SSRF-защита через safe_fetch_bytes внутри).
    try:
        extracted = fetch_and_extract_url(url)
    except UnsafeURLError as exc:
        return _error_result("validation_error", str(exc))
    except RuntimeError as exc:
        # При ошибке скачивания/извлечения возвращаем ошибку и не создаём
        # мусорной записи в raw_queue.
        return _error_result("extraction_error", str(exc))

    title = extracted["title"] or args.topic_hint or url
    canonical_url = extracted["canonical_url"]
    raw_text = extracted["raw_text"]
    raw_hash = extracted["raw_hash"]
    if not raw_hash:
        raw_hash = hashlib.sha256((title + raw_text).encode("utf-8")).hexdigest()

    queue_id = state.enqueue(
        source_id=norm_source_id,
        external_id=extracted["external_id"],
        canonical_url=canonical_url,
        title=title,
        raw_text=raw_text,
        raw_hash=raw_hash,
    )
    if queue_id is None:
        return _error_result("invalid_argument", "URL уже существует в очереди (дубликат raw_hash)")

    return _ok_text(
        f"URL поставлен в очередь на индексацию\n"
        f"queue_id: {queue_id}\n"
        f"источник: {extracted['source_type']}\n"
        f"URL: {url}\n"
        f"raw_text символов: {len(raw_text)}\n"
        f"raw_hash: {raw_hash[:16]}..."
    )
